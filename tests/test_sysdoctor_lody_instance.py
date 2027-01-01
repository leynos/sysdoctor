"""Report the Lody worker's start and restarts beside the daemon's.

Fake process trees, log files and journal records fix every observed time, in
a zone one hour ahead of UTC so that local days and UTC log lines differ.
"""

import datetime as dt
import json
import os
import time
import typing as typ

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
import sysdoctor.lody_report as report_api

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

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
# Every replacement the runner launches, whether or not it lives to log a banner.
SPAWNED = "[daemon-runner] [starting] CLI process spawned (PID 41)"


@pytest.fixture
def restored_zone() -> cabc.Iterator[None]:
    """Reread the zone once the environment has been put back."""
    yield
    time.tzset()


@pytest.fixture
def fixed_clock(restored_zone: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the zone."""
    del restored_zone  # Set up first, so that it is torn down last.
    monkeypatch.setenv("TZ", "CET-1")
    time.tzset()


pytestmark = pytest.mark.usefixtures(fixed_clock.__name__)


def _utc(day: int, hour: int, minute: int, second: int = 0) -> float:
    """Return a moment in December 2026, given in UTC."""
    return dt.datetime(2026, 12, day, hour, minute, second, tzinfo=dt.UTC).timestamp()


def _line(stamp: float, message: str) -> str:
    """Render one line as Lody's file logger writes it."""
    moment = dt.datetime.fromtimestamp(stamp, dt.UTC)
    return f"{moment:%Y-%m-%dT%H:%M:%S}.000Z [INFO] {message}"


def _logs(home: Path, *lines: str, name: str = "2026-12-08") -> None:
    """Write these lines as a day's log under a temporary home."""
    logs = home / ".lody" / "logs"
    logs.mkdir(parents=True)
    (logs / f"{name}.log").write_text("\n".join(lines) + "\n")


OOM_MESSAGE = (
    "lody-daemon.service: A process of this unit has been killed by the OOM killer."
)


def _record(stamp: float, message: str = OOM_MESSAGE, unit: str | None = None) -> str:
    """Render one of the service manager's messages as the journal exports it."""
    fields = {"__REALTIME_TIMESTAMP": str(int(stamp * 1e6)), "MESSAGE": message}
    if message == OOM_MESSAGE:
        fields["USER_UNIT"] = unit or "lody-daemon.service"
    return json.dumps(fields)


def _reloaded(stamp: float) -> str:
    """Render the message that ends a daemon-reload."""
    return _record(stamp, "Reloading finished in 250 ms.")


def _journal(
    monkeypatch: pytest.MonkeyPatch,
    *kills: float,
    records: tuple[str, ...] = (),
    boot: tuple[str, ...] | None = (),
    failed: bool = False,
) -> list[list[str]]:
    """Script the OOM journal probe and record the commands issued."""
    calls: list[list[str]] = []
    if kills and not records:
        # An old reload shows that reload lines can be read at all.
        records = (_reloaded(DAEMON_START),)
    output = "\n".join([*(_record(kill) for kill in kills), *records])

    def probe(argv: list[str], _timeout: float) -> tuple[int, str, bool]:
        """Return the scripted records, or a failure."""
        calls.append(argv)
        reply = output
        if "--boot" in argv:
            reply = None if boot is None else "\n".join(boot)
        if failed or reply is None:
            return 2, "", True
        return (0, reply, False) if reply else (1, "", False)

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


def _sources(proc: Path) -> instance_api.Sources:
    """Read from a fake procfs and the logs beside it."""
    logs = instance_api.Logs(proc.parent / ".lody" / "logs")
    return instance_api.Sources(instance_api.Processes(proc, TICKS), logs)


def _observe(
    proc: Path,
    rose: tuple[float, float] | None = None,
    unit: dict[str, str] | None = None,
) -> instance_api.Instance:
    """Observe the running unit against a fake procfs."""
    moment = instance_api.Moment(NOW, rose)
    return instance_api.observe(
        UNIT if unit is None else unit, 3, _sources(proc), moment
    )


def test_a_worker_launched_with_the_daemon_is_said_to_be(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Without a restart there is no restart note and no journal query."""
    _logs(tmp_path, _line(_utc(8, 9, 0), STARTED))
    calls = _journal(monkeypatch)
    # Today, so that the scan of today's restarts covers the daemon's life.
    unit = UNIT | {"ExecMainStartTimestamp": "Tue 2026-12-08 10:00:00 CET"}
    proc = _tree(tmp_path, _utc(8, 9, 0) + 1)
    row = report_api.render(_observe(proc, unit=unit))
    assert row.startswith("daemon started Tue 2026-12-08 10:00:00 CET; "), (
        "the unit's own start leads"
    )
    ending = f"; worker started with the daemon (0 restarts today){ROW_END}"
    assert row.endswith(ending), "an unrestarted worker needs no second timestamp"
    assert not calls, "there is no crash to attribute"


def test_two_oom_kills_are_counted_and_attributed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A journalled kill shortly before each crash names its cause."""
    first, second = _utc(8, 16, 18), _utc(8, 16, 47)
    _logs(
        tmp_path,
        _line(first, CRASH.format("signal")),
        _line(first + 1, SPAWNED),
        _line(second, CRASH.format("signal")),
    )
    _journal(monkeypatch, first - 2, second + 1)
    observed = _observe(_tree(tmp_path, second + 1))
    row = report_api.render(observed)
    assert "; worker started Tue 2026-12-08 17:47:01 CET " in row, "latest worker"
    assert "(2 restarts today: 17:18 OOM kill, 17:47 OOM kill)" in row, (
        "both kills show although the unit never restarted"
    )
    worker = report_api.as_json(observed)["worker"]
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
    _logs(tmp_path, _line(crash, CRASH.format(code)))
    _journal(monkeypatch, crash - 60)
    row = report_api.render(_observe(_tree(tmp_path, crash + 1)))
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
        tmp_path,
        *(_line(start + index, text) for index, text in enumerate(lines)),
    )
    _journal(monkeypatch)
    row = report_api.render(_observe(_tree(tmp_path, start + 3)))
    assert "(1 restart today: 13:00 heap budget)" in row, (
        "a planned restart is counted once"
    )


@pytest.mark.parametrize(
    "message",
    [
        pytest.param(HEAP, id="announced-but-not-yet-restarted"),
        pytest.param(
            f"[start] [agent] the log said {CRASH.format('signal')}", id="quoted"
        ),
    ],
)
def test_lines_that_record_no_restart(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, message: str
) -> None:
    """A pending restart and words quoted by other components are not events."""
    _logs(tmp_path, _line(_utc(8, 12, 0), message))
    _journal(monkeypatch)
    assert _observe(_tree(tmp_path)).restarts == (), "nothing has restarted"


def _row_after(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    crashes: list[tuple[float, str]],
) -> str:
    """Render the row for these crashes, with a worker started after the last."""
    lines = [
        _line(stamp + offset, message)
        for stamp, code in crashes
        for offset, message in enumerate((CRASH.format(code), SPAWNED))
    ]
    _logs(tmp_path, *lines)
    _journal(monkeypatch)
    return report_api.render(_observe(_tree(tmp_path, crashes[-1][0] + 1)))


def test_the_local_day_spans_two_utc_dates(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A file named by local date holds the previous UTC day's last hour."""
    crashes = [(_utc(7, 22, 59), "1"), (_utc(7, 23, 1), "2")]
    row = _row_after(monkeypatch, tmp_path, crashes)
    assert "(1 restart today: 00:01 exit code 2)" in row, (
        "local midnight, not the UTC date, bounds the day"
    )


def test_a_heap_restart_that_straddles_midnight_counts_today(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The restart happens when the new worker starts, not when announced."""
    announced = _utc(7, 22, 59, 30)  # 23:59:30 on the 7th in the zone.
    _logs(tmp_path, _line(announced, HEAP), name="2026-12-07")
    logs = tmp_path / ".lody" / "logs"
    os.utime(logs / "2026-12-07.log", (announced, announced))
    (logs / "2026-12-08.log").write_text(_line(_utc(7, 23, 0, 30), STARTED) + "\n")
    _journal(monkeypatch)
    row = report_api.render(_observe(_tree(tmp_path)))
    assert "(1 restart today: 00:00 heap budget)" in row, row


def test_only_the_latest_restarts_are_listed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The count covers the day while the times stay short."""
    crashes = [(_utc(8, hour, 0), "1") for hour in range(8, 13)]
    row = _row_after(monkeypatch, tmp_path, crashes)
    assert (
        "(5 restarts today: 11:00 exit code 1, 12:00 exit code 1, 13:00 exit code 1)"
        in row
    ), "five restarts, three of them listed"


def test_a_missing_worker_is_a_finding(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The supervisor with no child is between restarts or has given up."""
    _logs(tmp_path, _line(_utc(8, 12, 0), CRASH.format("1")))
    _journal(monkeypatch)
    row = report_api.render(_observe(_tree(tmp_path, None)))
    assert "; worker not running (1 restart today: 13:00 exit code 1);" in row, (
        "the absent worker and its last crash both show"
    )


def test_an_ambiguous_worker_is_not_called_stopped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Two candidates are unknown, not absent."""
    _logs(tmp_path)
    _journal(monkeypatch)
    proc = _tree(tmp_path)
    _process(proc, "201", WORKER_ARGV, (RUNNER_PID, 0))
    row = report_api.render(_observe(proc))
    assert "worker unknown: Lody runner" in row, "the reason is given"
    assert "worker not running" not in row, "ambiguity is not absence"


def test_an_inactive_unit_has_no_worker(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A stopped daemon is not looked up in procfs."""
    _logs(tmp_path)
    _journal(monkeypatch)
    observed = instance_api.observe(
        {"ActiveState": "failed"},
        3,
        _sources(tmp_path / "proc"),
        instance_api.Moment(NOW),
    )
    assert report_api.as_json(observed)["daemon_started"] is None, (
        "no process, so no measured start"
    )
    assert observed.problem is instance_api.Problem.NOT_RUNNING, "nothing runs"


def test_the_row_and_json_shape_are_stable(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    snapshot: SnapshotAssertion,
) -> None:
    """Snapshot the wrapped row at the default width and the JSON object."""
    crash = _utc(8, 16, 47)
    _logs(tmp_path, _line(crash, CRASH.format("signal")))
    _journal(monkeypatch, crash)
    observed = _observe(_tree(tmp_path, crash + 1))
    monkeypatch.delenv("COLUMNS", raising=False)
    monkeypatch.setattr(os, "get_terminal_size", _no_terminal)
    dashboard_api._print_table(
        [("Lody instance", report_api.render(observed))], "now", None
    )
    table = capsys.readouterr().out
    assert table == snapshot(name="table"), "the row wraps at the default width"
    assert report_api.as_json(observed) == snapshot(name="json"), "JSON keys"


def _no_terminal(*_args: object) -> os.terminal_size:
    """Behave as when output is not a terminal."""
    raise OSError


def test_a_failed_unit_query_does_not_claim_the_worker_stopped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Without unit properties nothing is known about the worker."""
    _logs(tmp_path)
    _journal(monkeypatch)
    observed = instance_api.observe(
        {}, 3, _sources(tmp_path / "proc"), instance_api.Moment(NOW)
    )
    assert observed.problem is instance_api.Problem.UNIT_UNQUERIED, (
        "a failed query is not an observed absence"
    )
