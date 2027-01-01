"""Count every replacement of the worker once, whatever made the runner do it.

The line forms are those that Lody 0.122.0 writes: the supervisor's own lines
under ``[daemon-runner]`` and each worker's first line under ``[start]``.
"""

import itertools
import shutil
import typing as typ

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from test_sysdoctor_lody_instance import (
    UNIT,
    _journal,
    _line,
    _logs,
    _tree,
    _utc,
    fixed_clock,
    restored_zone,
)

import sysdoctor.lody_instance as instance_api
import sysdoctor.lody_restarts as restarts_api

if typ.TYPE_CHECKING:
    from pathlib import Path

__all__ = ["fixed_clock", "restored_zone"]

pytestmark = pytest.mark.usefixtures(fixed_clock.__name__)

LAUNCHED = "[daemon-runner] Lody CLI v0.122.0"
WORKER = "[start] Lody CLI v0.122.0"
HEAP = "[start] Loro WebAssembly live heap stays over its limit, then restarting"
REMOTE = "[daemon-runner] Worker requested remote restart; respawning."
CRASHED = "Worker crashed with exit code 1; retrying in 1s"
EXHAUSTED = "Worker exhausted its V8 heap; retrying in 1s"
OLDER = "Sun 2026-12-06 19:00:00 CET"
TODAY = "Tue 2026-12-08 10:00:00 CET"


def _retry(reason: str) -> tuple[str, str]:
    """Render a retry as the supervisor logs it: again when the timer fires."""
    return (
        f"[daemon-runner] [reconnecting] {reason}",
        f"[daemon-runner] [starting] {reason}",
    )


def _causes(*messages: str, launched: float | None = None) -> list[str]:
    """Parse these messages, logged ten seconds apart from noon."""
    noon = _utc(8, 12, 0)
    text = "\n".join(
        _line(noon + 10 * number, message) for number, message in enumerate(messages)
    )
    return [item.cause for item in restarts_api.parse_restarts(text, 0.0, launched)]


@pytest.mark.parametrize(
    ("messages", "causes"),
    [
        pytest.param((LAUNCHED, WORKER), [], id="the-daemons-own-worker"),
        pytest.param((WORKER,), ["unknown"], id="a-start-nothing-explains"),
        pytest.param(
            (LAUNCHED, WORKER, REMOTE, WORKER), ["remote restart"], id="remote"
        ),
        pytest.param((*_retry(EXHAUSTED), WORKER), ["V8 heap exhausted"], id="v8-heap"),
        pytest.param((*_retry(CRASHED), WORKER), ["exit code 1"], id="crash-once"),
        pytest.param(
            (*_retry(CRASHED), *_retry(CRASHED)),
            ["exit code 1", "exit code 1"],
            id="retries-without-a-worker",
        ),
        pytest.param(
            (WORKER, LAUNCHED, WORKER), ["unknown"], id="the-daemon-restarted"
        ),
    ],
)
def test_each_replacement_is_one_restart(
    messages: tuple[str, ...], causes: list[str]
) -> None:
    """A crash or announcement and the start after it are one event."""
    assert _causes(*messages) == causes, messages


@pytest.mark.parametrize(
    ("offset", "causes"),
    [(-1, []), (-3600, ["unknown"])],
    ids=["launch", "long-after"],
)
def test_without_the_supervisors_line_the_daemons_start_marks_the_launch(
    offset: int, causes: list[str]
) -> None:
    """A worker started as the daemon did is its launch, not a restart."""
    assert _causes(WORKER, launched=_utc(8, 12, 0) + offset) == causes, offset


EPISODES = {
    "crash": (*_retry(CRASHED), WORKER),
    "no-worker": _retry(CRASHED),
    "heap": (HEAP, WORKER),
    "heap-reported": (HEAP, *_retry(CRASHED), WORKER),
    "remote": (REMOTE, WORKER),
    "v8": (*_retry(EXHAUSTED), WORKER),
    "bare": (WORKER,),
}


# No deadline: pure parsing, and a loaded runner can stall any example.
@settings(deadline=None)
@given(episodes=st.lists(st.sampled_from(sorted(EPISODES)), max_size=8))
def test_the_count_is_one_per_replacement(episodes: list[str]) -> None:
    """Whatever the order, no replacement is lost or counted twice."""
    messages = [line for name in episodes for line in EPISODES[name]]
    # A start after a retry is that retry's worker, not a further replacement.
    retried = sum(
        pair == ("no-worker", "bare") for pair in itertools.pairwise(episodes)
    )
    counted = len(_causes(LAUNCHED, WORKER, *messages))
    assert counted == len(episodes) - retried, episodes


def test_a_replaced_worker_did_not_start_with_the_daemon(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A start that no line explains still ends the launched worker."""
    morning = _utc(8, 9, 0)
    lines = (LAUNCHED, WORKER, WORKER)
    _logs(
        monkeypatch,
        tmp_path,
        *(_line(morning + number, text) for number, text in enumerate(lines)),
    )
    _journal(monkeypatch)
    unit = UNIT | {"ExecMainStartTimestamp": TODAY}
    proc = _tree(tmp_path, morning + 2)
    row = instance_api.render(instance_api.observe(unit, 3, None, proc))
    assert "worker started with the daemon" not in row, row
    assert "(1 restart today: 10:00 unknown)" in row, row


@pytest.mark.parametrize(
    "case",
    [
        pytest.param((OLDER, "none", "unavailable"), id="no-directory"),
        pytest.param((TODAY, "empty", "unavailable"), id="launched-today"),
        pytest.param((OLDER, "empty", "0 restarts"), id="quiet-since-sunday"),
    ],
)
def test_no_log_for_today_proves_only_what_the_daemons_age_allows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, case: tuple[str, str, str]
) -> None:
    """A launch today would have been logged; a missing directory says nothing."""
    started, directory, phrase = case
    _logs(monkeypatch, tmp_path)
    (tmp_path / ".lody" / "logs" / "2026-12-08.log").unlink()
    if directory == "none":
        shutil.rmtree(tmp_path / ".lody")
    _journal(monkeypatch)
    unit = UNIT | {"ExecMainStartTimestamp": started}
    observed = instance_api.observe(unit, 3, None, _tree(tmp_path))
    row = instance_api.render(observed)
    assert (f"restarts today {phrase}" in row) or (f"({phrase} today)" in row), row
    worker = instance_api.as_json(observed)["worker"]
    assert worker["restarts_complete"] is (phrase == "0 restarts"), "JSON agrees"
    assert (worker["restarts"] is None) is (phrase == "unavailable"), "and no list"


def test_a_directly_launched_first_worker_is_not_a_restart(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """With no supervisor line, the unit's start still marks the launch."""
    morning = _utc(8, 9, 0)
    _logs(monkeypatch, tmp_path, _line(morning + 1, WORKER))
    _journal(monkeypatch)
    unit = UNIT | {"ExecMainStartTimestamp": TODAY}
    row = instance_api.render(
        instance_api.observe(unit, 3, None, _tree(tmp_path, morning + 1))
    )
    assert "worker started with the daemon (0 restarts today)" in row, row
