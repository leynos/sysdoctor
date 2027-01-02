"""Check that unreadable procfs and log inputs are named, not read as lifecycle.

A permission failure while scanning ``/proc`` must never read as "no worker; it
may be restarting", and a failed log read must never read as a quiet worker.
"""

import os
from pathlib import Path

import pytest
from test_sysdoctor_lody_runner import (
    RUNNER_PID,
    UNIT,
    WORKER_ARGV,
    WORKER_PID,
    _forbid_journal,
    _log_line,
    _logs,
    _process,
    _tree,
    _wasm,
)

import sysdoctor.lody as lody_api
import sysdoctor.lody_report as report_api
import sysdoctor.lody_worker as worker_api


def _prepared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, logs: bool = True
) -> Path:
    """Build the supervised tree with a measured heap and, by default, one log.

    Returns
    -------
    Path
        The fake procfs root.
    """
    proc = _tree(tmp_path)
    _wasm(proc, WORKER_PID, 1024)
    if logs:
        _logs(tmp_path, monkeypatch, _log_line(60))
    else:
        monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    _forbid_journal(monkeypatch)
    return proc


def _assert_logs_unavailable(row: str) -> None:
    """Assert the row names unreadable logs and does not read as a quiet worker."""
    assert "Unavailable: Lody logs could not be read" in row, "the cause is named"
    assert "No [event-loop] reading" not in row, "it does not look like a quiet worker"


def test_non_numeric_start_ticks_leave_the_worker_undatable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Refuse to date a worker whose start-ticks field is not a number."""
    proc = _prepared(tmp_path, monkeypatch)
    fields = ["S", RUNNER_PID, *["0"] * 17, "xx"]
    (proc / WORKER_PID / "stat").write_text(f"{WORKER_PID} (n) {' '.join(fields)}\n")
    row = lody_api.lody_memory(UNIT, 3, proc)
    assert worker_api.start_time(WORKER_PID, proc) is None, "bad ticks give no date"
    assert "Unavailable: cannot date the Lody worker" in row, "the row says so"


def test_scan_limit_bounds_the_process_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stop scanning at ``SCAN_LIMIT`` entries rather than walk a huge table."""
    proc = _tree(tmp_path)
    monkeypatch.setattr(worker_api, "SCAN_LIMIT", 0)
    assert worker_api.resolve_worker(RUNNER_PID, proc).pid is None, (
        "no entry is examined once the limit is spent"
    )


def test_failed_process_scan_is_named_not_a_lifecycle_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Report an unreadable process table instead of a missing worker."""
    proc = _tree(tmp_path)

    def refuse(_path: object) -> object:
        """Fail as a hardened procfs would."""
        message = "hidepid"
        raise PermissionError(message)

    monkeypatch.setattr(os, "scandir", refuse)
    row = lody_api.lody_memory(UNIT, 3, proc)
    assert "procfs unreadable" in row, "the scan failure is named"
    assert "restarting" not in row, "it is not presented as a lifecycle state"


def _refuse(
    monkeypatch: pytest.MonkeyPatch, method: str, *names: str, parent: str = ""
) -> None:
    """Make ``Path.<method>`` raise ``PermissionError`` for matching paths.

    A path matches when its name is in ``names`` and, when given, its parent
    directory's name is ``parent``. Injecting the failure keeps the tests
    independent of the uid that runs them.
    """
    real = getattr(Path, method)

    def guarded(self: Path, *args: object, **kwargs: object) -> object:
        """Refuse the chosen paths and defer to the real method otherwise."""
        is_target = self.name in names
        is_scoped = not parent or self.parent.name == parent
        if is_target and is_scoped:
            message = f"injected refusal for {self}"
            raise PermissionError(message)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, method, guarded)


def test_unreadable_runner_cmdline_is_not_a_direct_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Do not measure a runner as a worker because its command line is unreadable."""
    proc = _tree(tmp_path)
    _refuse(monkeypatch, "read_text", "cmdline", parent=RUNNER_PID)
    worker = worker_api.resolve_worker(RUNNER_PID, proc)
    assert worker.pid is None, "an unreadable runner has no resolved worker"
    assert "procfs unreadable" in report_api.worker_words(worker.reason), (
        "the cause is named"
    )


@pytest.mark.parametrize(
    ("extra_worker", "refused_pid"),
    [(None, WORKER_PID), ("201", "201")],
    ids=["hides-the-only-worker", "hides-a-second-worker"],
)
def test_an_unreadable_entry_is_never_ignored(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    extra_worker: str | None,
    refused_pid: str,
) -> None:
    """Name no worker while an unreadable entry could be, or hide, one."""
    proc = _tree(tmp_path)
    if extra_worker:
        _process(proc, extra_worker, WORKER_ARGV, (RUNNER_PID, 0))
    _refuse(monkeypatch, "read_text", "stat", parent=refused_pid)
    worker = worker_api.resolve_worker(RUNNER_PID, proc)
    assert worker.pid is None, "a hidden entry makes the lookup untrustworthy"
    assert "procfs unreadable" in report_api.worker_words(worker.reason), (
        "the hidden entry is named"
    )


def test_a_truncated_scan_does_not_resolve_a_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Report an incomplete scan instead of trusting what it saw before the cap."""
    proc = _tree(tmp_path)
    monkeypatch.setattr(worker_api, "SCAN_LIMIT", 1)
    worker = worker_api.resolve_worker(RUNNER_PID, proc)
    assert worker.pid is None, "entries beyond the bound may hold a second worker"
    assert "scan stopped" in report_api.worker_words(worker.reason), (
        "the truncation is named"
    )
    assert "restarting" not in report_api.worker_words(worker.reason), (
        "it is not a lifecycle state"
    )


def test_a_scan_that_fits_the_limit_is_complete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Do not call a scan truncated when it ended exactly at the bound."""
    proc = _tree(tmp_path)
    total = len(list(proc.iterdir()))
    monkeypatch.setattr(worker_api, "SCAN_LIMIT", total)
    assert worker_api.resolve_worker(RUNNER_PID, proc).pid == WORKER_PID, (
        "a full scan within the bound still resolves"
    )


def test_unlistable_log_directory_is_unavailable_not_quiet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Report unreadable evidence when ``~/.lody/logs`` cannot be listed."""
    proc = _prepared(tmp_path, monkeypatch)
    _refuse(monkeypatch, "iterdir", "logs")
    _assert_logs_unavailable(lody_api.lody_memory(UNIT, 3, proc))


def test_a_log_whose_stat_fails_is_unavailable_not_quiet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Report a log that vanished or was refused after the listing succeeded."""
    proc = _prepared(tmp_path, monkeypatch)
    _refuse(monkeypatch, "stat", "2026-12-03.log")
    _assert_logs_unavailable(lody_api.lody_memory(UNIT, 3, proc))


def test_absent_log_directory_is_a_quiet_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Treat a log directory that does not exist yet as no readings, not a failure."""
    proc = _prepared(tmp_path, monkeypatch, logs=False)
    row = lody_api.lody_memory(UNIT, 3, proc)
    assert "No [event-loop] reading from this daemon yet" in row, "nothing is logged"


def test_start_time_converts_ticks_since_boot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Add the start ticks, at the clock's tick rate, to the boot time."""
    (tmp_path / "stat").write_text("btime 1000\n")
    _process(tmp_path, "7", ["x"], ("1", 250))
    assert worker_api.start_time("7", tmp_path, ticks=100) == pytest.approx(1002.5), (
        "250 ticks at 100 per second follow boot by 2.5 seconds"
    )


@pytest.mark.parametrize(
    ("reason", "words"),
    [
        pytest.param(
            worker_api.CommandLineUnreadable("7"),
            "procfs unreadable: cannot read the command line of PID 7",
            id="command-line",
        ),
        pytest.param(
            worker_api.TableUnreadable("Permission denied"),
            "procfs unreadable: cannot scan the process table (Permission denied)",
            id="table",
        ),
        pytest.param(
            worker_api.LookupIncomplete("7", hidden=2, scan_limit=9),
            "Lody runner (PID 7) worker lookup incomplete (procfs unreadable: 2 "
            "process entries; scan stopped at 9 entries), so no worker is named",
            id="incomplete",
        ),
        pytest.param(
            worker_api.SeveralWorkers("7", 2),
            "Lody runner (PID 7) has 2 worker processes; it may be restarting",
            id="several",
        ),
        pytest.param(
            worker_api.NoWorker("7"),
            "Lody runner (PID 7) has no worker process; it may be restarting",
            id="none",
        ),
    ],
)
def test_each_reason_for_no_worker_has_its_words(
    reason: worker_api.Reason, words: str
) -> None:
    """The lookup gives a typed reason, and the report alone words it."""
    assert report_api.worker_words(reason) == words, reason
    assert worker_api.Worker(None, reason=reason).missing is (
        words.endswith("has no worker process; it may be restarting")
    ), "only a complete, empty scan means that the worker is missing"
