"""Exercise the Lody memory row for a daemon launched by ``daemon-runner``.

Synthetic process trees and log files isolate the two process shapes the
unit can have: the worker as ``MainPID``, and a runner whose child is the
worker.
"""

import datetime as dt
import os
import time
import typing as typ
from pathlib import Path

import sysdoctor.command as command_api
import sysdoctor.lody as lody_api
import sysdoctor.lody_logs as logs_api
import sysdoctor.lody_worker as worker_api

if typ.TYPE_CHECKING:
    import pytest

RUNNER_PID = "100"
WORKER_PID = "200"
RUNNER_ARGV = ["node", "/home/o/.bun/bin/lody", "daemon-runner"]
WORKER_ARGV = ["node", "--max-old-space-size=4096", "/home/o/.bun/bin/lody", "start"]
UNIT = {"ActiveState": "active", "MainPID": RUNNER_PID}
BOOT = 1_700_000_000
WORKER_AGE = 600.0


def _process(
    proc: Path, pid: str, argv: list[str], lineage: tuple[str, int] = ("1", 0)
) -> None:
    """Add one process to a fake procfs, given its parent and start ticks."""
    parent, ticks = lineage
    directory = proc / pid
    directory.mkdir(parents=True)
    (directory / "cmdline").write_bytes("\0".join(argv).encode() + b"\0")
    # The command name holds a space and a parenthesis to prove that fields
    # are counted from the last closing parenthesis.
    fields = ["S", parent, *["0"] * 17, str(ticks)]
    (directory / "stat").write_text(f"{pid} (no de) ) {' '.join(fields)} 0 0\n")


def _wasm(proc: Path, pid: str, mib: int) -> None:
    """Give one process a WASM reservation holding ``mib`` accessible MiB."""
    start = 0x7F0000000000
    accessible = start + (mib << 20)
    reserved = start + (10240 << 20)
    (proc / pid / "maps").write_text(
        f"{start:x}-{accessible:x} rw-p 00000000 00:00 0\n"
        f"{accessible:x}-{reserved:x} ---p 00000000 00:00 0\n"
    )


def _tree(tmp_path: Path, *, boot: bool = True) -> Path:
    """Build a runner (PID 100) with its worker (PID 200), started WORKER_AGE ago.

    Returns
    -------
    Path
        The fake procfs root.
    """
    proc = tmp_path / "proc"
    proc.mkdir()
    ticks = os.sysconf("SC_CLK_TCK")
    started = time.time() - WORKER_AGE
    _process(proc, RUNNER_PID, RUNNER_ARGV)
    _process(
        proc,
        WORKER_PID,
        WORKER_ARGV,
        (RUNNER_PID, int((started - BOOT) * ticks)),
    )
    if boot:
        (proc / "stat").write_text(f"cpu 1 2 3\nbtime {BOOT}\n")
    return proc


def _log_line(age: float, *, external: int = 3000, buffers: int = 500) -> str:
    """Render one Lody file-log ``[event-loop]`` line, as Lody formats it.

    Returns
    -------
    str
        The line, led by the ISO timestamp Lody's file logger writes.
    """
    stamp = dt.datetime.fromtimestamp(time.time() - age, dt.UTC)
    return (
        f"{stamp.isoformat(timespec='milliseconds').replace('+00:00', 'Z')} [WARN] "
        "[event-loop] lody start timer lag detected: fired 9000ms late "
        "(threshold=5000ms interval=1000ms elapsed=10000ms cpu=1ms cpuRatio=0.10 "
        "rss=6291MiB heapUsed=868MiB heapLimit=4144MiB heapUsedPct=20.9 "
        f"external={external}MiB arrayBuffers={buffers}MiB)"
    )


def _logs(home: Path, monkeypatch: pytest.MonkeyPatch, *lines: str) -> None:
    """Point Lody's log directory at a temporary home holding these lines."""
    logs = home / ".lody" / "logs"
    logs.mkdir(parents=True)
    (logs / "2026-12-03.log").write_text("\n".join(lines) + "\n")
    monkeypatch.setattr(Path, "home", lambda: home)


def _forbid_journal(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Record journal probes; a runner-supervised row must issue none.

    Returns
    -------
    list[list[str]]
        The commands issued, which stays empty when the log path is used.
    """
    calls: list[list[str]] = []

    def probe(argv: list[str], _timeout: float) -> tuple[int, str, bool]:
        """Record the command and report an empty journal."""
        calls.append(argv)
        return 1, "", False

    monkeypatch.setattr(command_api, "run_probe", probe)
    return calls


def test_runner_row_measures_the_worker_not_the_runner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Read the WASM heap from the child and its readings from Lody's logs."""
    proc = _tree(tmp_path)
    _wasm(proc, WORKER_PID, 2048)
    _wasm(proc, RUNNER_PID, 64)
    _logs(
        tmp_path,
        monkeypatch,
        _log_line(WORKER_AGE + 3600, external=9000, buffers=0),
        _log_line(120),
    )
    calls = _forbid_journal(monkeypatch)
    row = lody_api.lody_memory(UNIT, 3, proc)
    assert row.startswith(
        f"worker PID {WORKER_PID} under runner PID {RUNNER_PID}; "
        "WASM heap 2048/4096 MiB (50%); "
    ), "the child's heap leads and the runner's map is ignored"
    assert "latest of 1 readings" in row, "a reading from an earlier worker is dropped"
    assert "non-ArrayBuffer external 2500 MiB (peak 2500)" in row, (
        "the reading's external figure is reported"
    )
    assert not calls, "the worker's output never reaches the journal under a runner"


def test_runner_row_without_a_logged_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Say so plainly when the worker has logged no event-loop line yet."""
    proc = _tree(tmp_path)
    _wasm(proc, WORKER_PID, 1024)
    _logs(tmp_path, monkeypatch, "2026-12-03T00:00:00.000Z [INFO] started")
    _forbid_journal(monkeypatch)
    row = lody_api.lody_memory(UNIT, 3, proc)
    assert "WASM heap 1024/4096 MiB" in row, "the map is still measured"
    assert "No [event-loop] reading from this daemon yet" in row, (
        "an empty log is reported as no reading yet"
    )


def test_runner_row_refuses_readings_it_cannot_date(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Report unavailable rather than attribute old log lines to this worker."""
    proc = _tree(tmp_path, boot=False)
    _wasm(proc, WORKER_PID, 1024)
    _logs(tmp_path, monkeypatch, _log_line(120))
    _forbid_journal(monkeypatch)
    row = lody_api.lody_memory(UNIT, 3, proc)
    assert "WASM heap 1024/4096 MiB" in row, "the map is still measurable"
    assert "Unavailable: cannot date the Lody worker" in row, (
        "the undatable worker is reported unavailable"
    )
    assert "latest of" not in row, "no reading is attributed to the worker"


def test_runner_without_a_worker_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Report the gap between a drain and the respawn instead of a number."""
    proc = tmp_path / "proc"
    proc.mkdir()
    _process(proc, RUNNER_PID, RUNNER_ARGV)
    _process(proc, "300", ["sleep", "1"], (RUNNER_PID, 0))
    _forbid_journal(monkeypatch)
    row = lody_api.lody_memory(UNIT, 3, proc)
    assert row == (
        f"Unavailable: Lody runner (PID {RUNNER_PID}) has no worker process; "
        "it may be restarting"
    ), "an unrelated child is not mistaken for the worker"


def test_runner_with_two_workers_is_ambiguous(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Refuse to pick between two candidate workers."""
    proc = _tree(tmp_path)
    _process(proc, "201", WORKER_ARGV, (RUNNER_PID, 0))
    _forbid_journal(monkeypatch)
    row = lody_api.lody_memory(UNIT, 3, proc)
    assert "has 2 worker processes" in row, "two candidates are reported as such"


def test_a_worker_of_another_parent_is_not_adopted(tmp_path: Path) -> None:
    """Only the runner's own children count as its worker."""
    proc = tmp_path / "proc"
    proc.mkdir()
    _process(proc, RUNNER_PID, RUNNER_ARGV)
    _process(proc, WORKER_PID, WORKER_ARGV, ("999", 0))
    assert worker_api.resolve_worker(RUNNER_PID, proc).pid is None, (
        "a worker of another parent is not adopted"
    )


def test_direct_worker_keeps_the_journal_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Measure a ``lody start`` main process exactly as before the runner."""
    proc = tmp_path / "proc"
    proc.mkdir()
    _process(proc, RUNNER_PID, ["node", "/home/o/.bun/bin/lody", "start"])
    _wasm(proc, RUNNER_PID, 512)
    calls = _forbid_journal(monkeypatch)
    row = lody_api.lody_memory(UNIT, 3, proc)
    assert row.startswith("WASM heap 512/4096 MiB"), "no worker prefix is added"
    assert len(calls) == 1, "exactly one journal read is issued"
    assert f"_PID={RUNNER_PID}" in calls[0], "the journal is read for MainPID"
    assert worker_api.resolve_worker(RUNNER_PID, proc) == worker_api.Worker(
        RUNNER_PID
    ), "a direct worker resolves to MainPID"


def test_logs_with_nul_bytes_and_rotated_names_are_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Attribute readings from NUL-laden rotated logs despite a corrupt archive."""
    proc = _tree(tmp_path)
    _wasm(proc, WORKER_PID, 1024)
    logs = tmp_path / ".lody" / "logs"
    logs.mkdir(parents=True)
    torn = "\0\0\0" + _log_line(120, external=3000, buffers=500)
    (logs / "2026-12-03.log.1").write_bytes(f"{torn}\n\0\0 junk\n".encode())
    (logs / "2026-12-02.log.gz").write_bytes(b"\x1f\x8b not a real archive")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    _forbid_journal(monkeypatch)
    row = lody_api.lody_memory(UNIT, 3, proc)
    assert "latest of 1 readings" in row, (
        "a reading behind NUL padding in a rotated log is still attributed"
    )
    assert "non-ArrayBuffer external 2500 MiB" in row, "its figures are parsed"


def _unreadable_log_reads(
    monkeypatch: pytest.MonkeyPatch, *, failing: set[str]
) -> None:
    """Make Lody's log reader raise ``PermissionError`` for the named files."""
    activity = logs_api.activity_api
    real_chunk = activity.log_chunk

    def chunk(path: Path) -> object:
        """Fail for the chosen file names and read the rest normally."""
        if path.name in failing:
            raise PermissionError(path.name)
        return real_chunk(path)

    monkeypatch.setattr(activity, "log_chunk", chunk)


def test_runner_row_reports_every_log_read_failing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed log read must not look like a quiet worker."""
    proc = _tree(tmp_path)
    _wasm(proc, WORKER_PID, 1024)
    _logs(tmp_path, monkeypatch, _log_line(120))
    _unreadable_log_reads(monkeypatch, failing={"2026-12-03.log"})
    _forbid_journal(monkeypatch)
    row = lody_api.lody_memory(UNIT, 3, proc)
    assert "WASM heap 1024/4096 MiB" in row, "the map is still measured"
    assert "Unavailable: Lody logs could not be read" in row, (
        "total read failure is reported unavailable"
    )
    assert "No [event-loop] reading" not in row, "failure is not reported as quiet"


def test_runner_row_reports_partial_log_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep readings from logs that were read and flag the ones that were not."""
    proc = _tree(tmp_path)
    _wasm(proc, WORKER_PID, 1024)
    _logs(tmp_path, monkeypatch, _log_line(120))
    (tmp_path / ".lody" / "logs" / "2026-12-04.log").write_text("x\n")
    _unreadable_log_reads(monkeypatch, failing={"2026-12-04.log"})
    _forbid_journal(monkeypatch)
    row = lody_api.lody_memory(UNIT, 3, proc)
    assert "latest of 1 readings" in row, "the successful read is kept"
    assert "Partial: 1 of 2 Lody logs could not be read" in row, (
        "the unreadable log is disclosed"
    )


def test_runner_row_drops_readings_when_the_worker_is_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Do not pair the old worker's map with a successor's log readings."""
    proc = _tree(tmp_path)
    _wasm(proc, WORKER_PID, 1024)
    _logs(tmp_path, monkeypatch, _log_line(120))
    real_text = logs_api.log_text

    def replace_then_read(since: float) -> object:
        """Swap in a successor worker as the log is read."""
        (proc / WORKER_PID / "stat").write_text(
            f"{WORKER_PID} (x) S {RUNNER_PID} " + " ".join(["0"] * 17) + " 99999 0 0\n"
        )
        return real_text(since)

    monkeypatch.setattr(logs_api, "log_text", replace_then_read)
    _forbid_journal(monkeypatch)
    row = lody_api.lody_memory(UNIT, 3, proc)
    assert "Unavailable: the Lody worker was replaced" in row, "replacement is stated"
    assert "latest of" not in row, "no reading is attributed across workers"
