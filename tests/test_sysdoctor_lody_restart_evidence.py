"""Qualify restart causes and counts by the evidence that was readable.

Kill evidence comes from the cgroup counter and the unit journal; restarts
come from Lody's logs. Each can be missing without the others. A day's log on a
busy host is larger than the budget the other rows read, so the restart scan
streams the whole of it and stops only at its own caps.
"""

import gzip
from pathlib import Path

import pytest
from test_sysdoctor_lody_instance import (
    CRASH,
    NOW,
    _journal,
    _line,
    _logs,
    _observe,
    _tree,
    _utc,
    fixed_clock,
    restored_zone,
)

import sysdoctor.activity as activity_api
import sysdoctor.lody_instance as instance_api
import sysdoctor.lody_restart_scan as scan_api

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
    _logs(monkeypatch, tmp_path, _line(crash, CRASH.format("signal")))
    _journal(monkeypatch)
    observed = _observe(_tree(tmp_path, crash + 1), rose=window)
    assert [item.cause for item in observed.restarts or ()] == [cause], (
        "the counter covers only crashes that the window's kill could explain"
    )


def test_a_failed_journal_probe_is_stated(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Missing kill evidence must not read as proof of another cause."""
    _logs(monkeypatch, tmp_path, _line(_utc(8, 12, 0), CRASH.format("signal")))
    _journal(monkeypatch, failed=True)
    row = instance_api.render(_observe(_tree(tmp_path)))
    assert "13:00 signal; OOM journal unavailable)" in row, "the gap is named"


def _observe_beside_a_corrupt_archive(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *lines: str
) -> instance_api.Instance:
    """Observe with one unreadable archive and, given lines, one readable log."""
    _logs(monkeypatch, tmp_path, *lines)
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
    assert "restarts today unavailable" in instance_api.render(observed), (
        "the failure shows in the row"
    )
    assert instance_api.as_json(observed)["worker"]["restarts"] is None, (
        "JSON must not report an empty list"
    )


def test_a_partly_read_log_gives_a_lower_bound(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An unreadable archive means restarts may be missing."""
    crash = _line(_utc(8, 12, 0), CRASH.format("1"))
    observed = _observe_beside_a_corrupt_archive(monkeypatch, tmp_path, crash)
    assert "(at least 1 restart today: " in instance_api.render(observed), (
        "a partial scan cannot give an exact count"
    )
    assert instance_api.as_json(observed)["worker"]["restarts_complete"] is False, (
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
    monkeypatch.setattr(Path, "home", lambda: home)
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
    row = instance_api.render(observed)
    assert "(1 restart today: 10:00 exit code 134)" in row, row
    assert instance_api.as_json(observed)["worker"]["restarts_complete"] is True, (
        "a fully read day is complete"
    )


@pytest.mark.parametrize(
    ("cap", "value"),
    [("BYTE_CAP", 200), ("TIME_CAP_SECONDS", -1.0), ("KEPT_CAP", 0)],
)
def test_a_cap_that_is_hit_says_the_logs_were_partly_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cap: str, value: float
) -> None:
    """Only a cap or an unreadable log leaves the scan incomplete."""
    crash = _line(_utc(8, 9, 0), CRASH.format("1"))
    filler = _line(_utc(8, 9, 1), "[agent] " + "x" * 200)
    _write(monkeypatch, tmp_path, "2026-12-08.log", f"{crash}\n{filler}\n".encode())
    monkeypatch.setattr(scan_api, cap, value)
    observed = _observe(_tree(tmp_path))
    assert "partly read" in instance_api.render(observed) or "at least " in (
        instance_api.render(observed)
    ), "the row must not claim a full count"
    assert instance_api.as_json(observed)["worker"]["restarts_complete"] is False, (
        "JSON marks the list incomplete"
    )


def test_nul_runs_and_long_lines_do_not_hide_a_crash(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A torn write's NUL bytes are dropped, however long the run."""
    crash = _line(_utc(8, 9, 0), CRASH.format("1"))
    data = b"y" * (3 * scan_api.LINE_CAP) + b"\n"
    data += b"\0" * (2 * scan_api.LINE_CAP) + crash.encode()
    _write(monkeypatch, tmp_path, "2026-12-08.log", data)
    row = instance_api.render(_observe(_tree(tmp_path)))
    assert "(1 restart today: 10:00 exit code 1)" in row, row
