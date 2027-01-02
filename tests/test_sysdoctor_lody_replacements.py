"""Count every replacement of the worker once, whatever made the runner do it.

The line forms are those that Lody 0.122.0 writes: the supervisor's own lines
under ``[daemon-runner]`` and each worker's first line under ``[start]``.
"""

import itertools
import os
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
    _observe,
    _tree,
    _utc,
    fixed_clock,
    restored_zone,
)

import sysdoctor.lody_events as events_api
import sysdoctor.lody_log_lines as lines_api
import sysdoctor.lody_report as report_api
import sysdoctor.lody_restarts as restarts_api

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

__all__ = ["fixed_clock", "restored_zone"]

pytestmark = pytest.mark.usefixtures(fixed_clock.__name__)

LAUNCHED = "[daemon-runner] Lody CLI v0.122.0"
WORKER = "[start] Lody CLI v0.122.0"
HEAP = "[start] Loro WebAssembly live heap stays over its limit, then restarting"
REMOTE = "[daemon-runner] Worker requested remote restart; respawning."
PREPARING = "[daemon-runner] [starting] Preparing CLI process"
SPAWNED = "[daemon-runner] [starting] CLI process spawned (PID 41)"
CRASHED = "Worker crashed with exit code 1; retrying in 1s"
EXHAUSTED = "Worker exhausted its V8 heap; retrying in 1s"
OLDER = "Sun 2026-12-06 19:00:00 CET"
TODAY = "Tue 2026-12-08 10:00:00 CET"


def _retry(reason: str) -> tuple[str, ...]:
    """Render one retry as the supervisor may log it, once in each phase.

    It publishes the retry again when the runtime probe gives up, and when the
    timer fires.
    """
    return tuple(
        f"[daemon-runner] [{phase}] {reason}"
        for phase in ("reconnecting", "reconnecting", "offline", "starting")
    )


def _run(reason: str) -> tuple[str, ...]:
    """Render a replacement that is spawned and then goes without a banner."""
    return (PREPARING, SPAWNED, *_retry(reason))


def _causes(*messages: str, launched: float | None = None) -> list[str]:
    """Parse these messages, logged ten seconds apart from noon."""
    noon = _utc(8, 12, 0)
    text = "\n".join(
        _line(noon + 10 * number, message) for number, message in enumerate(messages)
    )
    events = lines_api.read_events(text)
    found = restarts_api.find_restarts(events, 0.0, launched)
    return [report_api.cause_words(item.cause) for item in found]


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
        pytest.param(_retry(CRASHED), ["exit code 1"], id="one-retry-many-phases"),
        pytest.param(
            (*_run(CRASHED), *_run(CRASHED)),
            ["exit code 1", "exit code 1"],
            id="replacements-without-a-banner",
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
    "crash": (*_run(CRASHED), WORKER),
    "no-worker": _run(CRASHED),
    "heap": (HEAP, WORKER),
    "heap-reported": (HEAP, *_run(CRASHED), WORKER),
    "remote": (REMOTE, WORKER),
    "remote-then-crash": (REMOTE, *_run(CRASHED), WORKER),
    "v8": (*_run(EXHAUSTED), WORKER),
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
    # A worker asked for a replacement, and the replacement then crashed.
    further = episodes.count("remote-then-crash")
    counted = len(_causes(LAUNCHED, WORKER, *messages))
    assert counted == len(episodes) + further - retried, episodes


type _Find = cabc.Callable[
    [cabc.Sequence[events_api.Event], float], list[restarts_api.Restart]
]
_EPISODE_LISTS = st.lists(st.sampled_from(sorted(EPISODES)), min_size=1, max_size=8)


def _events(episodes: list[str]) -> list[events_api.Event]:
    """Read the events of a launch and these episodes, ten seconds a line."""
    lines = (LAUNCHED, WORKER, *(line for name in episodes for line in EPISODES[name]))
    noon = _utc(8, 12, 0)
    return lines_api.read_events(
        "\n".join(_line(noon + 10 * number, text) for number, text in enumerate(lines))
    )


def _check_arrival_order(find: _Find) -> None:
    """Require ``find`` to give one result however the events arrive."""

    @settings(deadline=None, database=None)
    @given(episodes=_EPISODE_LISTS, data=st.data())
    def check(episodes: list[str], data: st.DataObject) -> None:
        """Compare a shuffle of the events with the events in time order."""
        events = _events(episodes)
        shuffled = data.draw(st.permutations(events))
        assert find(shuffled, 0.0) == find(events, 0.0), "arrival order matters"

    check()


def _check_since(find: _Find) -> None:
    """Require a later ``since`` only to leave out the earlier restarts."""

    @settings(deadline=None, database=None)
    @given(episodes=_EPISODE_LISTS, data=st.data())
    def check(episodes: list[str], data: st.DataObject) -> None:
        """Compare a drawn day's start with the whole history."""
        events = _events(episodes)
        since = data.draw(st.sampled_from(events)).at + data.draw(
            st.sampled_from([-1, 0, 1])
        )
        everything = find(events, 0.0)
        found = find(events, since)
        assert found == [item for item in everything if item.at >= since], (
            "the earlier restarts alone are left out"
        )
        assert [item.at for item in found] == sorted(item.at for item in found), (
            "oldest first"
        )

    check()


def test_the_order_of_arrival_does_not_matter() -> None:
    """The events are read in time order, whatever order they come in."""
    _check_arrival_order(restarts_api.find_restarts)


def test_since_only_leaves_out_the_earlier_restarts() -> None:
    """What happened before ``since`` still explains what happened after."""
    _check_since(restarts_api.find_restarts)


def _read_unsorted(
    events: cabc.Sequence[events_api.Event], since: float
) -> list[restarts_api.Restart]:
    """Read the events as they arrive."""
    history = restarts_api._History()
    for event in events:
        history.read(event)
    return [item for item in history.found if item.at >= since]


def _filter_before_reading(
    events: cabc.Sequence[events_api.Event], since: float
) -> list[restarts_api.Restart]:
    """Drop the earlier events, and so what they explain."""
    later = [event for event in events if event.at >= since]
    return restarts_api.find_restarts(later, since)


def test_the_order_property_catches_a_missing_sort() -> None:
    """Plant the fault of trusting the order of arrival."""
    with pytest.raises(AssertionError, match="arrival order"):
        _check_arrival_order(_read_unsorted)


def test_the_since_property_catches_filtering_before_reading() -> None:
    """Plant the fault of forgetting what came before ``since``."""
    with pytest.raises(AssertionError, match="left out"):
        _check_since(_filter_before_reading)


@pytest.mark.parametrize(
    ("report", "cause", "words"),
    [
        ("with exit code 137", events_api.ExitStatus(137), "exit code 137"),
        ("with exit code signal", events_api.Cause.SIGNAL, "signal"),
        ("with exit code oops", events_api.UnrecognizedExit("oops"), "oops"),
    ],
    ids=["status", "signal", "unrecognized"],
)
def test_the_runners_report_becomes_a_typed_exit(
    report: str, cause: events_api.ExitCause, words: str
) -> None:
    """Only the log reader knows how the runner words an exit."""
    line = f"[daemon-runner] [reconnecting] Worker crashed {report}; retrying in 4s"
    events = lines_api.read_events(_line(_utc(8, 12, 0), line))
    assert events == [events_api.RetryPublished(_utc(8, 12, 0), cause, 4)], report
    assert report_api.cause_words(cause) == words, cause


def test_a_replaced_worker_did_not_start_with_the_daemon(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A start that no line explains still ends the launched worker."""
    morning = _utc(8, 9, 0)
    lines = (LAUNCHED, WORKER, WORKER)
    _logs(
        tmp_path,
        *(_line(morning + number, text) for number, text in enumerate(lines)),
    )
    _journal(monkeypatch)
    unit = UNIT | {"ExecMainStartTimestamp": TODAY}
    proc = _tree(tmp_path, morning + 2)
    row = report_api.render(_observe(proc, unit=unit))
    assert "worker started with the daemon" not in row, row
    assert "(1 restart today: 10:00 unknown)" in row, row


@pytest.mark.parametrize(
    "case",
    [
        pytest.param((OLDER, "none", "unavailable"), id="no-directory"),
        pytest.param((TODAY, "empty", "unavailable"), id="launched-today"),
        pytest.param((OLDER, "empty", "unavailable"), id="quiet-since-sunday"),
        pytest.param((OLDER, "yesterdays", "unavailable"), id="only-yesterdays-log"),
    ],
)
def test_no_log_for_today_leaves_the_restarts_unavailable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, case: tuple[str, str, str]
) -> None:
    """Without a log for today there is nothing to count from."""
    started, directory, phrase = case
    _logs(tmp_path)
    log = tmp_path / ".lody" / "logs" / "2026-12-08.log"
    if directory == "yesterdays":
        # Written a minute before midnight: read for announcements only.
        os.utime(log, (_utc(7, 22, 59), _utc(7, 22, 59)))
    else:
        log.unlink()
    if directory == "none":
        shutil.rmtree(tmp_path / ".lody")
    _journal(monkeypatch)
    unit = UNIT | {"ExecMainStartTimestamp": started}
    observed = _observe(_tree(tmp_path), unit=unit)
    row = report_api.render(observed)
    assert f"restarts today {phrase}" in row, row
    worker = report_api.as_json(observed)["worker"]
    assert worker["restarts"] is None, "JSON has no list either"
    assert worker["restarts_complete"] is False, "and does not call it complete"


def test_a_directly_launched_first_worker_is_not_a_restart(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """With no supervisor line, the unit's start still marks the launch."""
    morning = _utc(8, 9, 0)
    _logs(tmp_path, _line(morning + 1, WORKER))
    _journal(monkeypatch)
    unit = UNIT | {"ExecMainStartTimestamp": TODAY}
    row = report_api.render(_observe(_tree(tmp_path, morning + 1), unit=unit))
    assert "worker started with the daemon (0 restarts today)" in row, row


def _restarts_after(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    lines: tuple[tuple[float, str], ...],
    *kills: float,
) -> str:
    """Render the row for these dated lines and journalled kills."""
    _logs(tmp_path, *itertools.starmap(_line, lines))
    _journal(monkeypatch, *kills)
    return report_api.render(_observe(_tree(tmp_path)))


def test_a_crash_after_a_remote_restart_is_its_own_restart(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The replacement was already running, so its kill is a second event."""
    asked, crash = _utc(8, 12, 0), _utc(8, 12, 5)
    lines = ((asked, REMOTE), (crash, _retry(CRASHED)[0]), (crash + 2, WORKER))
    row = _restarts_after(monkeypatch, tmp_path, lines, crash - 1)
    assert "(2 restarts today: 13:00 remote restart, 13:05 OOM kill)" in row, row


def test_a_requested_restart_keeps_its_cause_beside_a_kill(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A kill in the margin of a request does not explain the request away."""
    asked = _utc(8, 12, 0)
    _logs(tmp_path, _line(asked, REMOTE), _line(asked + 2, WORKER))
    _journal(monkeypatch, asked + 1)
    observed = _observe(_tree(tmp_path))
    row = report_api.render(observed)
    assert "(1 restart today: 13:00 remote restart)" in row, row
    restarts = report_api.as_json(observed)["worker"]["restarts"]
    assert [item["cause"] for item in restarts] == ["remote restart"], restarts


@pytest.mark.parametrize(
    ("crash", "count"),
    [
        pytest.param(_utc(7, 22, 59, 59), "(0 restarts today)", id="before-midnight"),
        pytest.param(_utc(7, 23, 0, 1), "(1 restart today: 00:00 ", id="after-it"),
    ],
)
def test_a_restart_belongs_to_the_day_of_its_crash(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, crash: float, count: str
) -> None:
    """A replacement after midnight does not move the crash to the new day."""
    lines = ((crash, _retry(CRASHED)[0]), (_utc(7, 23, 0, 30), WORKER))
    row = _restarts_after(monkeypatch, tmp_path, lines)
    assert count in row, row


def test_a_retry_still_waiting_already_counts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The crash is the event, whether or not a replacement has started."""
    lines = ((_utc(8, 12, 0), _retry(CRASHED)[0]),)
    row = _restarts_after(monkeypatch, tmp_path, lines)
    assert "(1 restart today: 13:00 exit code 1)" in row, row
