"""Read OOM kills from the service manager's own journal messages.

The manager repeats its OOM notice for a unit at the end of every
daemon-reload, although nothing was killed, so a notice that closely follows
"Reloading finished" is not evidence of a kill.
"""

import typing as typ

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from test_sysdoctor_lody_instance import (
    CRASH,
    _journal,
    _line,
    _logs,
    _observe,
    _record,
    _reloaded,
    _tree,
    _utc,
    fixed_clock,
    restored_zone,
)

import sysdoctor.command as command_api
import sysdoctor.lody_instance as instance_api
import sysdoctor.lody_restarts as restarts_api

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

__all__ = ["fixed_clock", "restored_zone"]

pytestmark = pytest.mark.usefixtures(fixed_clock.__name__)


def test_the_query_reads_the_managers_messages_not_the_units_output() -> None:
    """Keep the read fast and complete on a busy journal.

    ``-u UNIT`` with ``--grep`` searches everything the unit ever wrote, which
    on a busy host takes longer than a probe may. The manager writes both
    messages, so matching the writer is enough; its reload message names no
    unit, so the notice's unit is read from a field.
    """
    vector = command_api.LODY_OOM_JOURNAL
    options = set(vector)
    wanted = {
        "_COMM=systemd",
        "killed by the OOM killer|Reloading finished",
        "--output-fields=MESSAGE,USER_UNIT",
    }
    assert wanted <= options, "the manager's two messages, with the notice's unit"
    assert "-u" not in options, "never the unit's whole output"


def _row(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, crash: float, *records: str
) -> str:
    """Render the row for one crash beside these journal messages."""
    _logs(monkeypatch, tmp_path, _line(crash, CRASH.format("signal")))
    _journal(monkeypatch, records=records)
    return instance_api.render(_observe(_tree(tmp_path, crash + 1)))


@pytest.mark.parametrize(
    ("after_reload", "cause"),
    [
        pytest.param((), "signal", id="only-the-repeated-notice"),
        pytest.param((3,), "OOM kill", id="and-a-genuine-kill-in-the-same-minute"),
    ],
)
def test_only_a_genuine_notice_names_a_kill_after_a_reload(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    after_reload: tuple[int, ...],
    cause: str,
) -> None:
    """The notice beside a reload is dropped, and no other with it."""
    crash = _utc(8, 12, 0)
    records = (
        _reloaded(crash - 40),
        _record(crash - 39.9),
        *(_record(crash - before) for before in after_reload),
    )
    assert f"13:00 {cause})" in _row(monkeypatch, tmp_path, crash, *records), (
        "a repeated notice names no kill"
    )


def test_another_units_notice_is_not_this_units_kill(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The manager writes the notice for slices and other units too."""
    crash = _utc(8, 12, 0)
    other = _record(crash - 3, unit="app.slice")
    assert "13:00 signal)" in _row(monkeypatch, tmp_path, crash, other), (
        "the notice's own unit decides"
    )


def test_many_kills_without_a_crash_line_are_not_restarts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The kernel can kill a worker's child many times without a restart."""
    _logs(monkeypatch, tmp_path, _line(_utc(8, 9, 0), "[agent] done"))
    calls = _journal(monkeypatch, *(_utc(8, 12, minute) for minute in range(20)))
    observed = _observe(_tree(tmp_path))
    assert observed.restarts == (), "only Lody's log lines record restarts"
    assert "restart" not in instance_api.render(observed), "and the row says none"
    assert not calls, "there is no crash to attribute"


def test_a_full_journal_result_is_incomplete(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Older messages may be missing, including the reload before the oldest."""
    crash = _utc(8, 12, 0)
    limit = command_api.LODY_OOM_RECORDS
    later = tuple(_reloaded(crash + 60 + index) for index in range(limit - 1))
    row = _row(monkeypatch, tmp_path, crash, _record(crash - 3), *later)
    assert "13:00 signal; OOM journal incomplete)" in row, (
        "the oldest notice cannot be shown to be genuine"
    )


# Reloads and kills on a coarse grid, so that some land within a second.
_MOMENTS = st.lists(st.integers(0, 400).map(lambda tick: tick / 4), max_size=12)


def _check_only_genuine_kills_remain(
    keep: cabc.Callable[[list[float], list[float]], list[float]],
) -> None:
    """Require ``keep`` to drop every echo and no kill clear of a reload."""

    # No deadline: this checks filtering, and a loaded runner can stall it.
    @settings(deadline=None, database=None)
    @given(kills=_MOMENTS, reloads=_MOMENTS)
    def check(kills: list[float], reloads: list[float]) -> None:
        """Mix genuine notices with the echo each reload writes."""
        echoes = [reload + 0.05 for reload in reloads]
        kept = keep(sorted(kills + echoes), reloads)
        clear = [
            kill
            for kill in kills
            if not any(0 <= kill - reload <= 1 for reload in reloads)
        ]
        assert sorted(set(kept)) == sorted(set(clear) - set(echoes)), "genuine only"

    check()


def test_any_mix_of_kills_and_reloads_keeps_only_the_genuine_kills() -> None:
    """A kill within a second after a reload cannot be told from its echo."""
    _check_only_genuine_kills_remain(restarts_api.genuine_kills)


def test_the_property_catches_a_filter_that_keeps_echoes() -> None:
    """Plant the fault the filter exists to prevent."""
    with pytest.raises(AssertionError, match="genuine only"):
        _check_only_genuine_kills_remain(lambda notices, _reloads: notices)
