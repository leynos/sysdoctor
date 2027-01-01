"""Qualify restart causes and counts by the evidence that was readable.

Kill evidence comes from the cgroup counter and the unit journal; restarts
come from Lody's logs. Each can be missing without the others. A day's log on a
busy host is larger than the budget the other rows read, so the restart scan
streams the whole of it and stops only at its own caps.
"""

import dataclasses
import gzip
import itertools
import math
import os
import typing as typ

import pytest
from test_sysdoctor_lody_instance import (
    CRASH,
    HEAP,
    NOW,
    SPAWNED,
    STARTED,
    UNIT,
    _journal,
    _line,
    _logs,
    _observe,
    _sources,
    _tree,
    _utc,
    fixed_clock,
    restored_zone,
)

import sysdoctor.activity as activity_api
import sysdoctor.lody_instance as instance_api
import sysdoctor.lody_report as report_api
import sysdoctor.lody_restart_files as files_api
import sysdoctor.lody_restart_scan as scan_api

if typ.TYPE_CHECKING:
    from pathlib import Path

__all__ = ["fixed_clock", "restored_zone"]

pytestmark = pytest.mark.usefixtures(fixed_clock.__name__)


@pytest.mark.parametrize(
    ("offset", "cause"),
    [
        pytest.param(-5, "signal", id="before-the-window"),
        pytest.param(1, "OOM kill", id="inside-the-window"),
        pytest.param(9, "OOM kill", id="logged-just-after"),
        pytest.param(30, "signal", id="long-after"),
    ],
)
def test_a_rise_in_the_cgroup_counter_only_explains_crashes_near_its_window(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, offset: int, cause: str
) -> None:
    """A kill seen inside the window cannot have caused an earlier crash."""
    window = (NOW - 100, NOW - 97)
    crash = window[0] + offset
    _logs(tmp_path, _line(crash, CRASH.format("signal")))
    _journal(monkeypatch)
    observed = _observe(_tree(tmp_path, crash + 1), rose=window)
    words = [report_api.cause_words(item.cause) for item in observed.restarts or ()]
    assert words == [cause], (
        "the counter covers only crashes that the window's kill could explain"
    )


def test_a_failed_journal_probe_is_stated(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Missing kill evidence must not read as proof of another cause."""
    _logs(tmp_path, _line(_utc(8, 12, 0), CRASH.format("signal")))
    _journal(monkeypatch, failed=True)
    row = report_api.render(_observe(_tree(tmp_path)))
    assert "13:00 signal; OOM journal unavailable)" in row, "the gap is named"


def _observe_beside_a_corrupt_archive(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *lines: str
) -> instance_api.Instance:
    """Observe with one unreadable archive and, given lines, one readable log."""
    _logs(tmp_path, *lines)
    (tmp_path / ".lody" / "logs" / "2026-12-07.log.gz").write_bytes(b"not gzip")
    if not lines:
        (tmp_path / ".lody" / "logs" / "2026-12-08.log").unlink()
    _journal(monkeypatch)
    return _observe(_tree(tmp_path))


def test_unreadable_logs_are_not_an_empty_restart_list(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A failed read leaves restarts unknown in the row and in JSON."""
    observed = _observe_beside_a_corrupt_archive(monkeypatch, tmp_path)
    assert "restarts today unavailable" in report_api.render(observed), (
        "the failure shows in the row"
    )
    assert report_api.as_json(observed)["worker"]["restarts"] is None, (
        "JSON must not report an empty list"
    )


def test_a_partly_read_log_gives_a_lower_bound(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An unreadable archive means restarts may be missing."""
    crash = _line(_utc(8, 12, 0), CRASH.format("1"))
    observed = _observe_beside_a_corrupt_archive(monkeypatch, tmp_path, crash)
    assert "(at least 1 restart today: " in report_api.render(observed), (
        "a partial scan cannot give an exact count"
    )
    assert report_api.as_json(observed)["worker"]["restarts_complete"] is False, (
        "JSON marks the list incomplete"
    )


def _busy_day() -> str:
    """Render a crash followed by more chatter than the shared budget holds."""
    noise = _line(_utc(8, 12, 0), "[agent] " + "x" * 200)
    lines = activity_api.LOG_BUDGET // len(noise) + 1000
    crash = _line(_utc(8, 9, 0), CRASH.format("134"))
    return "\n".join([crash, *[noise] * lines]) + "\n"


def _write(monkeypatch: pytest.MonkeyPatch, home: Path, name: str, data: bytes) -> None:
    """Write one log file into a temporary home."""
    logs = home / ".lody" / "logs"
    logs.mkdir(parents=True)
    (logs / name).write_bytes(data)
    _journal(monkeypatch)


@pytest.mark.parametrize("name", ["2026-12-08.log", "2026-12-08.log.gz"])
def test_an_early_crash_in_a_large_log_is_counted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str
) -> None:
    """The whole day is scanned, so the count is exact."""
    data = _busy_day().encode()
    if name.endswith(".gz"):
        data = gzip.compress(data, compresslevel=1)
    _write(monkeypatch, tmp_path, name, data)
    observed = _observe(_tree(tmp_path))
    row = report_api.render(observed)
    assert "(1 restart today: 10:00 exit code 134)" in row, row
    assert report_api.as_json(observed)["worker"]["restarts_complete"] is True, (
        "a fully read day is complete"
    )


NOTHING_KEPT = "(no restart seen today; Lody logs only partly read)"


@pytest.mark.parametrize(
    ("cap", "phrase"),
    [
        # The crash is read before the bytes run out.
        (("BYTE_CAP", 200), "(at least 1 restart today: "),
        # Passed before the logs were listed, so nothing of today was read.
        (("TIME_CAP_SECONDS", -1.0), "restarts today unavailable"),
        # The first read is over the cap, so the log is opened and gives nothing.
        (("BYTE_CAP", 0), NOTHING_KEPT),
        # Spent before any log was opened.
        (("KEPT_CAP", 0), "restarts today unavailable"),
    ],
)
def test_a_cap_that_is_hit_says_the_logs_were_partly_read(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    cap: tuple[str, float],
    phrase: str,
) -> None:
    """Only a cap or an unreadable log leaves the scan incomplete."""
    crash = _line(_utc(8, 9, 0), CRASH.format("1"))
    filler = _line(_utc(8, 9, 1), "[agent] " + "x" * 200)
    _write(monkeypatch, tmp_path, "2026-12-08.log", f"{crash}\n{filler}\n".encode())
    monkeypatch.setattr(scan_api, *cap)
    observed = _observe(_tree(tmp_path))
    row = report_api.render(observed)
    assert phrase in row, row
    assert report_api.as_json(observed)["worker"]["restarts_complete"] is False, (
        "JSON marks the list incomplete"
    )


def test_nul_runs_and_long_lines_do_not_hide_a_crash(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A torn write's NUL bytes are dropped, however long the run."""
    crash = _line(_utc(8, 9, 0), CRASH.format("1"))
    data = b"y" * (3 * files_api.LINE_CAP) + b"\n"
    data += b"\0" * (2 * files_api.LINE_CAP) + crash.encode()
    _write(monkeypatch, tmp_path, "2026-12-08.log", data)
    row = report_api.render(_observe(_tree(tmp_path)))
    assert "(1 restart today: 10:00 exit code 1)" in row, row


def test_the_time_cap_is_measured_on_the_clock_given(tmp_path: Path) -> None:
    """A clock past the deadline stops the pass, whatever the real one says."""
    _logs(tmp_path, _line(_utc(8, 9, 0), CRASH.format("1")))
    # The listing and the file boundary are in time; the first read is late.
    readings = iter([0.0, 0.0, 0.0, scan_api.TIME_CAP_SECONDS + 1])
    logs = tmp_path / ".lody" / "logs"
    found = scan_api.restart_lines(0.0, logs, lambda: next(readings))
    assert (found.truncated, found.text) == (True, ""), found


def test_a_truncated_archive_still_gives_what_was_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A missing trailer loses the end of an archive, not the lines before it."""
    crash = _line(_utc(8, 9, 0), CRASH.format("1"))
    data = gzip.compress(f"{crash}\n".encode())[:-8]
    _write(monkeypatch, tmp_path, "2026-12-08.log.gz", data)
    row = report_api.render(_observe(_tree(tmp_path)))
    assert "(at least 1 restart today: 10:00 exit code 1)" in row, row


def test_a_deadline_that_passes_while_listing_reads_no_log(tmp_path: Path) -> None:
    """The time cap starts before the logs are found, not at the first read."""
    _logs(tmp_path, _line(_utc(8, 9, 0), CRASH.format("1")))
    readings = itertools.chain([0.0], itertools.repeat(scan_api.TIME_CAP_SECONDS + 1))
    logs = tmp_path / ".lody" / "logs"
    found = scan_api.restart_lines(0.0, logs, lambda: next(readings))
    assert (found.truncated, found.read, found.newest) == (True, 0, -math.inf), found


def test_an_empty_log_left_unread_still_marks_the_pass_cut(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A cap is checked at each file, whether or not the file holds anything."""
    _logs(tmp_path, _line(_utc(8, 9, 0), CRASH.format("1")))
    older = tmp_path / ".lody" / "logs" / "2026-12-07.log"
    older.write_bytes(b"")
    os.utime(older, (NOW - 86400, NOW - 86400))
    monkeypatch.setattr(scan_api, "KEPT_CAP", 1)
    found = scan_api.restart_lines(0.0, tmp_path / ".lody" / "logs")
    assert (found.truncated, found.read) == (True, 1), found


def test_a_listing_cut_at_its_cap_says_the_logs_were_partly_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Entries past the cap are not looked at, so the count is a lower bound."""
    _logs(tmp_path, _line(_utc(8, 9, 0), CRASH.format("1")))
    (tmp_path / ".lody" / "logs" / "2026-12-07.log").write_bytes(b"")
    monkeypatch.setattr(files_api, "CANDIDATE_CAP", 1)
    found = scan_api.restart_lines(0.0, tmp_path / ".lody" / "logs")
    assert (found.truncated, found.read) == (True, 1), found


def test_the_time_cap_is_read_on_the_observations_clock(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A deadline that passes during the first read is the observer's to set."""
    _logs(tmp_path, _line(_utc(8, 9, 0), CRASH.format("1")))
    _journal(monkeypatch)
    late = scan_api.TIME_CAP_SECONDS + 1
    readings = itertools.chain([0.0, 0.0, 0.0], itertools.repeat(late))
    sources = _sources(_tree(tmp_path))
    logs = dataclasses.replace(sources.logs, monotonic=lambda: next(readings))
    sources = dataclasses.replace(sources, logs=logs)
    observed = instance_api.observe(UNIT, 3, sources, instance_api.Moment(NOW))
    assert NOTHING_KEPT in report_api.render(observed), observed


def test_the_day_starts_where_the_observation_says(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Restarts are counted from the local day's start that the sources give."""
    _logs(tmp_path, _line(_utc(8, 9, 0), CRASH.format("1")))
    _journal(monkeypatch)
    sources = _sources(_tree(tmp_path))
    logs = dataclasses.replace(sources.logs, day_start=lambda _now: _utc(8, 10, 0))
    sources = dataclasses.replace(sources, logs=logs)
    observed = instance_api.observe(UNIT, 3, sources, instance_api.Moment(NOW))
    assert "(0 restarts today)" in report_api.render(observed), observed


# 00:00:30 local: the replacement of a worker that went just before midnight.
AFTER_MIDNIGHT = _utc(7, 23, 0, 30)
BEFORE_MIDNIGHT = _utc(7, 22, 59, 59)
# 00:00:03 local: soon enough for a four-second retry to be a repeat.
JUST_AFTER = _utc(7, 23, 0, 3)
REPEAT = "[daemon-runner] [{}] Worker crashed with exit code 1; retrying in 4s"
WAITING = REPEAT.format("reconnecting")


def _observe_over_midnight(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    today: tuple[tuple[float, str], ...],
    yesterday: bytes,
) -> instance_api.Instance:
    """Observe with these lines today and this archive for the day before."""
    _logs(tmp_path, *itertools.starmap(_line, today))
    (tmp_path / ".lody" / "logs" / "2026-12-07.log.gz").write_bytes(yesterday)
    _journal(monkeypatch)
    return _observe(_tree(tmp_path))


@pytest.mark.parametrize(
    ("today", "count"),
    [
        pytest.param(
            ((AFTER_MIDNIGHT, STARTED),), "no restart seen", id="a-start-alone"
        ),
        pytest.param(
            ((AFTER_MIDNIGHT - 2, SPAWNED), (AFTER_MIDNIGHT, STARTED)),
            "no restart seen",
            id="a-start-and-its-spawn",
        ),
        pytest.param(
            ((BEFORE_MIDNIGHT - 5, HEAP), (AFTER_MIDNIGHT, STARTED)),
            "no restart seen",
            id="announced-yesterday",
        ),
        pytest.param(
            ((AFTER_MIDNIGHT, STARTED), (AFTER_MIDNIGHT + 60, STARTED)),
            "at least 1 restart",
            id="a-later-start",
        ),
        pytest.param(
            ((AFTER_MIDNIGHT - 5, CRASH.format("1")), (AFTER_MIDNIGHT, STARTED)),
            "at least 1 restart",
            id="its-crash-today",
        ),
        pytest.param(((JUST_AFTER, WAITING),), "no restart seen", id="repeat"),
        pytest.param(
            (
                (JUST_AFTER, WAITING),
                (JUST_AFTER + 1, REPEAT.format("offline")),
                (JUST_AFTER + 2, SPAWNED),
                (JUST_AFTER + 3, STARTED),
            ),
            "no restart seen",
            id="repeat-and-its-replacement",
        ),
        pytest.param(
            ((AFTER_MIDNIGHT, REPEAT.format("offline")),),
            "no restart seen",
            id="offline-form",
        ),
        pytest.param(
            ((_utc(8, 11, 0), REPEAT.format("starting")),),
            "no restart seen",
            id="starting-form-at-noon",
        ),
        pytest.param(
            ((_utc(8, 11, 0), WAITING),), "at least 1 restart", id="crash-at-noon"
        ),
    ],
)
def test_a_partial_scan_counts_only_restarts_that_are_certainly_todays(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    today: tuple[tuple[float, str], ...],
    count: str,
) -> None:
    """A start that nothing of today precedes may replace yesterday's worker."""
    observed = _observe_over_midnight(monkeypatch, tmp_path, today, b"not gzip")
    row = report_api.render(observed)
    assert f"({count} today" in row, row
    if count == "no restart seen":
        assert "Lody logs only partly read" in row, row
    worker = report_api.as_json(observed)["worker"]
    assert len(worker["restarts"]) == int(count.startswith("at least")), worker
    assert worker["restarts_complete"] is False, "the list may be short"


@pytest.mark.parametrize(
    "today",
    [
        pytest.param(((AFTER_MIDNIGHT, STARTED),), id="start"),
        pytest.param(((JUST_AFTER, WAITING), (AFTER_MIDNIGHT, STARTED)), id="repeat"),
    ],
)
def test_a_restart_whose_crash_was_read_from_yesterday_is_not_todays(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    today: tuple[tuple[float, str], ...],
) -> None:
    """With the whole scan, the crash dates the restart to yesterday."""
    crash = _line(BEFORE_MIDNIGHT, WAITING)
    observed = _observe_over_midnight(
        monkeypatch, tmp_path, today, gzip.compress(f"{crash}\n".encode())
    )
    row = report_api.render(observed)
    assert "(0 restarts today)" in row, row
    assert report_api.as_json(observed)["worker"]["restarts"] == [], "none today"
