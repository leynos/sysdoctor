"""Report the Lody worker's start and restarts beside the daemon's.

Fake process trees, log files and journal records fix every observed time, in
a zone one hour ahead of UTC so that local days and UTC log lines differ.
"""

import datetime as dt
import json
import os
import time
import typing as typ
from pathlib import Path

import pytest
from test_sysdoctor_lody_runner import (
    RUNNER_ARGV,
    RUNNER_PID,
    WORKER_ARGV,
    WORKER_PID,
    _process,
)

import sysdoctor.command as command_api
import sysdoctor.dashboard as dashboard_api
import sysdoctor.lody_instance as instance_api
import sysdoctor.lody_worker as worker_api

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from syrupy.assertion import SnapshotAssertion

TICKS = 100
# 2026-12-08 18:00:00 UTC, which is 19:00 in the zone under test.
NOW = dt.datetime(2026, 12, 8, 18, tzinfo=dt.UTC).timestamp()
DAEMON_START = NOW - 2 * 86400
BOOT = int(DAEMON_START) - 1000
UNIT = {
    "ActiveState": "active",
    "MainPID": RUNNER_PID,
    "ExecMainStartTimestamp": "Sun 2026-12-06 19:00:00 CET",
}
ROW_END = "; limit events are cumulative for the current cgroup, not rates"
CRASH = "[daemon-runner] Worker crashed with exit code {}; retrying in 1s"
HEAP = (
    "[start] Loro WebAssembly live heap stays over its limit (3600 MiB), "
    "then restarting"
)
STARTED = "[start] Lody CLI v0.122.0"


@pytest.fixture(autouse=True)
def _fixed_clock(monkeypatch: pytest.MonkeyPatch) -> cabc.Iterator[None]:
    """Pin the zone, the present and the tick rate."""
    monkeypatch.setenv("TZ", "CET-1")
    time.tzset()
    monkeypatch.setattr(instance_api.time, "time", lambda: NOW)
    monkeypatch.setattr(worker_api.os, "sysconf", lambda _name: TICKS)
    yield
    monkeypatch.undo()
    time.tzset()


def _utc(day: int, hour: int, minute: int, second: int = 0) -> float:
    """Return a moment in December 2026, given in UTC."""
    return dt.datetime(2026, 12, day, hour, minute, second, tzinfo=dt.UTC).timestamp()


def _line(stamp: float, message: str) -> str:
    """Render one line as Lody's file logger writes it."""
    moment = dt.datetime.fromtimestamp(stamp, dt.UTC)
    return f"{moment:%Y-%m-%dT%H:%M:%S}.000Z [INFO] {message}"


def _logs(
    monkeypatch: pytest.MonkeyPatch, home: Path, *lines: str, name: str = "2026-12-08"
) -> None:
    """Point Lody's log directory at a temporary home holding these lines."""
    logs = home / ".lody" / "logs"
    logs.mkdir(parents=True)
    (logs / f"{name}.log").write_text("\n".join(lines) + "\n")
    monkeypatch.setattr(Path, "home", lambda: home)


def _journal(
    monkeypatch: pytest.MonkeyPatch, *kills: float, failed: bool = False
) -> list[list[str]]:
    """Script the OOM journal probe and record the commands issued."""
    calls: list[list[str]] = []
    output = "\n".join(
        json.dumps({"__REALTIME_TIMESTAMP": str(int(kill * 1e6))}) for kill in kills
    )

    def probe(argv: list[str], _timeout: float) -> tuple[int, str, bool]:
        """Return the scripted records, or a failure."""
        calls.append(argv)
        if failed:
            return 2, "", True
        return (0, output, False) if kills else (1, "", False)

    monkeypatch.setattr(command_api, "run_probe", probe)
    return calls


def _tree(tmp_path: Path, worker_start: float | None = DAEMON_START) -> Path:
    """Build the runner and, unless it is absent, its worker."""
    proc = tmp_path / "proc"
    proc.mkdir()
    (proc / "stat").write_text(f"btime {BOOT}\n")
    runner_ticks = int((DAEMON_START - BOOT) * TICKS)
    _process(proc, RUNNER_PID, RUNNER_ARGV, ("1", runner_ticks))
    if worker_start is not None:
        ticks = int((worker_start - BOOT) * TICKS)
        _process(proc, WORKER_PID, WORKER_ARGV, (RUNNER_PID, ticks))
    return proc


def _observe(proc: Path, rose_since: float | None = None) -> instance_api.Instance:
    """Observe the running unit against a fake procfs."""
    return instance_api.observe(UNIT, 3, rose_since, proc)


def test_start_time_converts_ticks_since_boot(tmp_path: Path) -> None:
    """Add the start ticks, at the clock's tick rate, to the boot time."""
    (tmp_path / "stat").write_text("btime 1000\n")
    _process(tmp_path, "7", ["x"], ("1", 250))
    assert worker_api.start_time("7", tmp_path) == pytest.approx(1002.5), (
        "250 ticks at 100 per second follow boot by 2.5 seconds"
    )


def test_a_worker_launched_with_the_daemon_is_said_to_be(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Without a restart there is no restart note and no journal query."""
    _logs(monkeypatch, tmp_path, _line(_utc(8, 9, 0), STARTED))
    calls = _journal(monkeypatch)
    row = instance_api.render(_observe(_tree(tmp_path, DAEMON_START + 1)))
    assert row.startswith("daemon started Sun 2026-12-06 19:00:00 CET; "), (
        "the unit's own start leads"
    )
    assert row.endswith(f"; worker started with the daemon{ROW_END}"), (
        "an unrestarted worker needs no second timestamp"
    )
    assert not calls, "there is no crash to attribute"


def test_two_oom_kills_are_counted_and_attributed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A journalled kill shortly before each crash names its cause."""
    first, second = _utc(8, 16, 18), _utc(8, 16, 47)
    _logs(
        monkeypatch,
        tmp_path,
        _line(first, CRASH.format("signal")),
        _line(second, CRASH.format("signal")),
    )
    _journal(monkeypatch, first - 2, second + 1)
    observed = _observe(_tree(tmp_path, second + 1))
    row = instance_api.render(observed)
    assert "; worker started Tue 2026-12-08 17:47:01 CET " in row, "latest worker"
    assert "(2 restarts today: 17:18 OOM kill, 17:47 OOM kill)" in row, (
        "both kills show although the unit never restarted"
    )
    worker = instance_api.as_json(observed)["worker"]
    assert [item["cause"] for item in worker["restarts"]] == ["OOM kill"] * 2, (
        "JSON carries the same restarts"
    )
    assert worker["restarts"][0]["at"] == "2026-12-08T17:18:00+01:00", "local time"
    assert worker["pid"] == int(WORKER_PID), "the worker is identified"


@pytest.mark.parametrize(
    ("code", "cause"), [("signal", "signal"), ("134", "exit code 134")]
)
def test_a_crash_without_oom_evidence_keeps_its_exit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, code: str, cause: str
) -> None:
    """A kill long before the crash does not explain it."""
    crash = _utc(8, 12, 0)
    _logs(monkeypatch, tmp_path, _line(crash, CRASH.format(code)))
    _journal(monkeypatch, crash - 60)
    row = instance_api.render(_observe(_tree(tmp_path, crash + 1)))
    assert f"(1 restart today: 13:00 {cause})" in row, "the runner's report is kept"


@pytest.mark.parametrize(
    "after",
    [
        pytest.param([CRASH.format("75"), STARTED], id="reported-as-a-crash"),
        pytest.param([HEAP, STARTED], id="announced-twice"),
    ],
)
def test_a_planned_heap_restart_counts_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, after: list[str]
) -> None:
    """The announcement, the exit and the new worker are one restart."""
    start = _utc(8, 12, 0)
    lines = [HEAP, *after]
    _logs(
        monkeypatch,
        tmp_path,
        *(_line(start + index, text) for index, text in enumerate(lines)),
    )
    _journal(monkeypatch, start)
    row = instance_api.render(_observe(_tree(tmp_path, start + 3)))
    assert "(1 restart today: 13:00 heap budget)" in row, (
        "a planned restart is neither doubled nor called an OOM kill"
    )


def test_an_announcement_without_a_new_worker_is_not_a_restart(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A worker still waiting to restart has not restarted."""
    _logs(monkeypatch, tmp_path, _line(_utc(8, 12, 0), HEAP))
    _journal(monkeypatch)
    assert _observe(_tree(tmp_path)).restarts == (), "nothing has restarted yet"


def test_quoted_words_in_other_messages_are_not_events(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Only the runner's own lines record a crash."""
    quoted = f"[start] [agent] the log said {CRASH.format('signal')}"
    _logs(monkeypatch, tmp_path, _line(_utc(8, 12, 0), quoted))
    _journal(monkeypatch)
    assert _observe(_tree(tmp_path)).restarts == (), "quoted text is ignored"


def test_the_local_day_spans_two_utc_dates(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A file named by local date holds the previous UTC day's last hour."""
    _logs(
        monkeypatch,
        tmp_path,
        _line(_utc(7, 22, 59), CRASH.format("1")),
        _line(_utc(7, 23, 1), CRASH.format("2")),
    )
    _journal(monkeypatch)
    row = instance_api.render(_observe(_tree(tmp_path, _utc(7, 23, 2))))
    assert "(1 restart today: 00:01 exit code 2)" in row, (
        "local midnight, not the UTC date, bounds the day"
    )


def test_only_the_latest_restarts_are_listed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The count covers the day while the times stay short."""
    lines = [_line(_utc(8, hour, 0), CRASH.format("1")) for hour in range(8, 13)]
    _logs(monkeypatch, tmp_path, *lines)
    _journal(monkeypatch)
    row = instance_api.render(_observe(_tree(tmp_path, _utc(8, 12, 1))))
    assert (
        "(5 restarts today: 11:00 exit code 1, 12:00 exit code 1, 13:00 exit code 1)"
        in row
    ), "five restarts, three of them listed"


def test_a_rise_in_the_cgroup_counter_attributes_a_fresh_crash(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The counter covers a kill that the journal has not shown."""
    crash = NOW - 2
    _logs(monkeypatch, tmp_path, _line(crash, CRASH.format("signal")))
    _journal(monkeypatch)
    observed = _observe(_tree(tmp_path, crash + 1), rose_since=NOW - 3)
    assert "18:59 OOM kill" in instance_api.render(observed), (
        "a crash inside the window in which oom_kill rose is an OOM kill"
    )


def test_a_failed_journal_probe_is_stated(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Missing kill evidence must not read as proof of another cause."""
    _logs(monkeypatch, tmp_path, _line(_utc(8, 12, 0), CRASH.format("signal")))
    _journal(monkeypatch, failed=True)
    row = instance_api.render(_observe(_tree(tmp_path)))
    assert "13:00 signal; OOM journal unavailable)" in row, "the gap is named"


def test_unreadable_logs_are_not_an_empty_restart_list(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A failed read leaves restarts unknown in the row and in JSON."""
    _logs(monkeypatch, tmp_path)
    (tmp_path / ".lody" / "logs" / "2026-12-07.log.gz").write_bytes(b"not gzip")
    (tmp_path / ".lody" / "logs" / "2026-12-08.log").unlink()
    _journal(monkeypatch)
    observed = _observe(_tree(tmp_path))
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
    _logs(monkeypatch, tmp_path, _line(_utc(8, 12, 0), CRASH.format("1")))
    (tmp_path / ".lody" / "logs" / "2026-12-07.log.gz").write_bytes(b"not gzip")
    _journal(monkeypatch)
    observed = _observe(_tree(tmp_path))
    assert "(at least 1 restart today: " in instance_api.render(observed), (
        "a partial scan cannot give an exact count"
    )
    assert instance_api.as_json(observed)["worker"]["restarts_complete"] is False, (
        "JSON marks the list incomplete"
    )


def test_a_missing_worker_is_a_finding(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The supervisor with no child is between restarts or has given up."""
    _logs(monkeypatch, tmp_path, _line(_utc(8, 12, 0), CRASH.format("1")))
    _journal(monkeypatch)
    row = instance_api.render(_observe(_tree(tmp_path, None)))
    assert "; worker not running (1 restart today: 13:00 exit code 1);" in row, (
        "the absent worker and its last crash both show"
    )


def test_an_ambiguous_worker_is_not_called_stopped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Two candidates are unknown, not absent."""
    _logs(monkeypatch, tmp_path)
    _journal(monkeypatch)
    proc = _tree(tmp_path)
    _process(proc, "201", WORKER_ARGV, (RUNNER_PID, 0))
    row = instance_api.render(_observe(proc))
    assert "worker unknown: Lody runner" in row, "the reason is given"
    assert "worker not running" not in row, "ambiguity is not absence"


def test_an_inactive_unit_has_no_worker(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A stopped daemon is not looked up in procfs."""
    _logs(monkeypatch, tmp_path)
    _journal(monkeypatch)
    observed = instance_api.observe({"ActiveState": "failed"}, 3)
    assert instance_api.as_json(observed)["daemon_started"] is None, (
        "no process, so no measured start"
    )
    assert observed.problem == "worker not running", "nothing runs"


def test_the_row_and_json_shape_are_stable(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    snapshot: SnapshotAssertion,
) -> None:
    """Snapshot the wrapped row at the default width and the JSON object."""
    crash = _utc(8, 16, 47)
    _logs(monkeypatch, tmp_path, _line(crash, CRASH.format("signal")))
    _journal(monkeypatch, crash)
    observed = _observe(_tree(tmp_path, crash + 1))
    monkeypatch.delenv("COLUMNS", raising=False)
    monkeypatch.setattr(os, "get_terminal_size", _no_terminal)
    dashboard_api._print_table(
        [("Lody instance", instance_api.render(observed))], "now", None
    )
    table = capsys.readouterr().out
    assert table == snapshot(name="table"), "the row wraps at the default width"
    assert instance_api.as_json(observed) == snapshot(name="json"), "JSON keys"


def _no_terminal(*_args: object) -> os.terminal_size:
    """Behave as when output is not a terminal."""
    raise OSError


def test_a_failed_unit_query_does_not_claim_the_worker_stopped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Without unit properties nothing is known about the worker."""
    _logs(monkeypatch, tmp_path)
    _journal(monkeypatch)
    observed = instance_api.observe({}, 3)
    assert observed.problem == "worker unknown: the unit could not be queried", (
        "a failed query is not an observed absence"
    )
