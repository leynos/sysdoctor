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
    SPAWNED,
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
import sysdoctor.command_journals as journals_api
import sysdoctor.lody_kills as kills_api
import sysdoctor.lody_report as report_api

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

__all__ = ["fixed_clock", "restored_zone"]

pytestmark = pytest.mark.usefixtures(fixed_clock.__name__)


def test_the_query_reads_indexed_fields_of_the_managers_messages() -> None:
    """Keep the read fast on a large journal.

    ``--grep`` reads every message the manager ever wrote, and ``-u UNIT``
    everything the unit wrote; either can outlast a probe. Indexed fields name
    the two messages directly: the OOM notice's message ID, and the function
    that logs a reload, whose messages have no ID.
    """
    vector = command_api.LODY_OOM_JOURNAL
    start = vector.index("MESSAGE_ID=fe6faa94e7774663a0da52717891d8ef")
    assert vector[start + 1 : start + 4] == [
        "+",
        "_COMM=systemd",
        "CODE_FUNC=invoke_main_loop",
    ], "the notice by its ID, or a reload by the manager's function"
    assert {"--grep", "-u"}.isdisjoint(vector), "no scan of message text or unit"
    assert "--output-fields=MESSAGE,USER_UNIT" in vector, "the notice's unit"


def _row(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, crash: float, *records: str
) -> str:
    """Render the row for one crash beside these journal messages."""
    _logs(tmp_path, _line(crash, CRASH.format("signal")))
    _journal(monkeypatch, records=records)
    return report_api.render(_observe(_tree(tmp_path, crash + 1)))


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


def test_the_start_of_a_reload_does_not_discredit_a_notice(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The same function logs "Reloading...", which repeats no notice."""
    crash = _utc(8, 12, 0)
    records = (_record(crash - 3.5, "Reloading..."), _record(crash - 3))
    assert "13:00 OOM kill)" in _row(monkeypatch, tmp_path, crash, *records), (
        "only a finished reload repeats notices"
    )


@pytest.mark.parametrize(
    ("journal", "expected"),
    [
        pytest.param(((3,), ()), ("OOM kill)", False), id="one-notice-is-a-kill"),
        pytest.param(
            ((60, 3), ("Reloading...",)),
            ("OOM kill)", True),
            id="two-and-boot-has-lines",
        ),
        pytest.param(
            ((60, 3), ()),
            ("signal; OOM journal cannot tell: no reload record)", True),
            id="two-and-boot-has-none",
        ),
        pytest.param(
            ((60, 3), None),
            ("signal; OOM journal cannot tell: reload check failed)", True),
            id="two-and-the-check-fails",
        ),
    ],
)
def test_notices_without_a_reload_record_since_yesterday(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    journal: tuple[tuple[int, ...], tuple[str, ...] | None],
    expected: tuple[str, bool],
) -> None:
    """A day without a reload is normal; only repeats need a second look.

    Any line from the reload function since boot shows that its name still
    matches, so the notices are kills. With none, the function may have been
    renamed and the notices may be repeats.
    """
    (before, boot), (cause, checked) = journal, expected
    crash = _utc(8, 12, 0)
    _logs(tmp_path, _line(crash, CRASH.format("signal")))
    calls = _journal(
        monkeypatch,
        records=tuple(_record(crash - seconds) for seconds in before),
        boot=None if boot is None else tuple(_record(crash, text) for text in boot),
    )
    row = report_api.render(_observe(_tree(tmp_path, crash + 1)))
    assert f"13:00 {cause}" in row, row
    assert (command_api.LODY_RELOAD_CHECK in calls) is checked, (
        "the second read happens only for repeated notices"
    )


@pytest.mark.parametrize(
    ("boot", "cause"),
    [
        pytest.param(("Reloading finished in 90ms.",), "OOM kill", id="a-boot-line"),
        pytest.param((), "signal", id="no-boot-line"),
    ],
)
def test_two_real_kills_on_a_day_without_a_reload(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    boot: tuple[str, ...],
    cause: str,
) -> None:
    """A reload line from earlier in the boot is enough to name both kills."""
    first, second = _utc(8, 12, 0), _utc(8, 12, 30)
    crashes = (
        _line(first, CRASH.format("signal")),
        _line(first + 1, SPAWNED),
        _line(second, CRASH.format("signal")),
    )
    _logs(tmp_path, *crashes)
    _journal(
        monkeypatch,
        records=(_record(first - 3), _record(second - 3)),
        boot=tuple(_record(_utc(6, 12, 0), text) for text in boot),
    )
    row = report_api.render(_observe(_tree(tmp_path, second + 1)))
    assert f"13:00 {cause}, 13:30 {cause}" in row, row


def test_any_reload_line_since_yesterday_spares_the_second_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """With a reload line already read, repeated notices need no check."""
    crash = _utc(8, 12, 0)
    _logs(tmp_path, _line(crash, CRASH.format("signal")))
    records = (_reloaded(crash - 90), _record(crash - 60), _record(crash - 3))
    calls = _journal(monkeypatch, records=records)
    row = report_api.render(_observe(_tree(tmp_path, crash + 1)))
    assert "13:00 OOM kill)" in row, row
    assert command_api.LODY_RELOAD_CHECK not in calls, "no second read"


def test_the_reload_check_reads_one_indexed_line_of_this_boot() -> None:
    """Keep the second read as cheap as the first."""
    options = set(command_api.LODY_RELOAD_CHECK)
    assert {"--boot", "CODE_FUNC=invoke_main_loop", "-n", "1"} <= options, (
        "the newest line from the reload function since boot"
    )
    assert {"--grep", "-u", "--since"}.isdisjoint(options), "no text scan"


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
    _logs(tmp_path, _line(_utc(8, 9, 0), "[agent] done"))
    calls = _journal(monkeypatch, *(_utc(8, 12, minute) for minute in range(20)))
    observed = _observe(_tree(tmp_path))
    assert observed.restarts == (), "only Lody's log lines record restarts"
    assert "(0 restarts today)" in report_api.render(observed), "and the row says none"
    assert not calls, "there is no crash to attribute"


def test_a_full_journal_result_is_incomplete(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Older messages may be missing, including the reload before the oldest."""
    crash = _utc(8, 12, 0)
    limit = journals_api.LODY_OOM_RECORDS
    later = tuple(_reloaded(crash + 60 + index) for index in range(limit - 1))
    row = _row(monkeypatch, tmp_path, crash, _record(crash - 3), *later)
    assert "13:00 signal; OOM journal incomplete)" in row, (
        "the oldest notice cannot be shown to be genuine"
    )


# Reloads and kills on a coarse grid, so that some land within a second.
_MOMENTS = st.lists(st.integers(0, 400).map(lambda tick: tick / 4), max_size=12)


def _check_only_unexplained_notices_remain(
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


def test_any_mix_of_kills_and_reloads_keeps_only_unexplained_notices() -> None:
    """A kill within a second after a reload cannot be told from its echo."""
    _check_only_unexplained_notices_remain(kills_api.notices_no_reload_explains)


def test_the_property_catches_a_filter_that_keeps_echoes() -> None:
    """Plant the fault the filter exists to prevent."""
    with pytest.raises(AssertionError, match="genuine only"):
        _check_only_unexplained_notices_remain(lambda notices, _reloads: notices)


def test_classifying_takes_only_this_units_notices_and_finished_reloads() -> None:
    """Plain messages are sorted with no journal record in sight."""
    notice = "x: A process of this unit has been killed by the OOM killer."
    found = kills_api.classify(
        [
            kills_api.Message(1.0, notice, "a.service"),
            kills_api.Message(2.0, notice, "b.service"),
            kills_api.Message(3.0, "Reloading."),
        ],
        "a.service",
        complete_from=0.5,
    )
    assert found == kills_api.NoticeHistory(
        notices=[1.0], reloads=[], shows_reloads=True, complete_from=0.5
    ), found
