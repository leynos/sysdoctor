"""Hold the ``Lody instance`` row and JSON to what was actually observed.

Each case is a claim that could outrun its evidence: which child is the
worker, whether it ran as long as the daemon, why it restarted, and whether
the two outputs agree.
"""

import gzip
import os
import time
import typing as typ
from unittest import mock

import pytest
from test_sysdoctor_lody_instance import (
    CRASH,
    DAEMON_START,
    HEAP,
    NOW,
    STARTED,
    TICKS,
    UNIT,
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
from test_sysdoctor_lody_runner import RUNNER_ARGV, RUNNER_PID, _process

import sysdoctor.command as command_api
import sysdoctor.lody_events as events_api
import sysdoctor.lody_instance as instance_api
import sysdoctor.lody_report as report_api
import sysdoctor.lody_worker as worker_api

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

__all__ = ["fixed_clock", "restored_zone"]

pytestmark = pytest.mark.usefixtures(fixed_clock.__name__)

NODE = "/opt/node/bin/node"
PAYLOAD = f"/home/o/.lody/daemon-managed/payloads/{'0f' * 32}/index.js"
PACKAGED = "/home/o/lib/node_modules/lody/dist/index.js"
# 10:00 on the present day in the zone under test, and the same moment in UTC.
TODAY_TEXT = "Tue 2026-12-08 10:00:00 CET"
TODAY = _utc(8, 9, 0)


def _runner_with(tmp_path: Path, *children: list[str]) -> Path:
    """Build a runner whose children have these command lines."""
    proc = tmp_path / "proc"
    _process(proc, RUNNER_PID, RUNNER_ARGV)
    for number, argv in enumerate(children):
        _process(proc, str(300 + number), argv, (RUNNER_PID, 0))
    return proc


@pytest.mark.parametrize(
    "argv",
    [
        pytest.param([NODE, "--x=1", PAYLOAD, "start"], id="managed-payload"),
        pytest.param([NODE, PACKAGED, "start", "--verbose"], id="arguments-follow"),
        pytest.param(["/home/o/.bun/bin/lody", "start"], id="run-directly"),
    ],
)
def test_the_lody_cli_started_by_the_runner_is_the_worker(
    tmp_path: Path, argv: list[str]
) -> None:
    """The worker may be given further arguments after ``start``."""
    proc = _runner_with(tmp_path, argv)
    assert worker_api.resolve_worker(RUNNER_PID, proc).pid == "300", argv


def test_another_child_ending_in_start_is_not_the_worker(tmp_path: Path) -> None:
    """Only the Lody CLI counts, whatever another helper is told to start."""
    proc = _runner_with(
        tmp_path,
        ["/usr/bin/npm", "run", "start"],
        [NODE, "/home/o/.lody/plugins/helper.js", "start"],
        [NODE, PAYLOAD, "start"],
    )
    assert worker_api.resolve_worker(RUNNER_PID, proc).pid == "302", "one worker"


def _today(
    tmp_path: Path, worker_start: float, state: str = "active"
) -> instance_api.Instance:
    """Observe a daemon that started this morning."""
    unit = UNIT | {"ActiveState": state, "ExecMainStartTimestamp": TODAY_TEXT}
    return _observe(_tree(tmp_path, worker_start), unit=unit)


@pytest.mark.parametrize(
    ("lines", "phrase"),
    [
        pytest.param((), "worker started with the daemon", id="never-restarted"),
        pytest.param(
            (_line(TODAY + 20, CRASH.format("1")),),
            "worker started Tue 2026-12-08 10:00:21 CET",
            id="restarted-within-the-minute",
        ),
    ],
)
def test_only_an_unrestarted_worker_is_said_to_start_with_the_daemon(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    lines: tuple[str, ...],
    phrase: str,
) -> None:
    """A worker replaced in the first minute is not the one the daemon launched."""
    _logs(tmp_path, *lines)
    _journal(monkeypatch)
    row = report_api.render(_today(tmp_path, TODAY + 21))
    assert f"; {phrase} (" in row, row


def test_unread_logs_cannot_show_that_the_worker_never_restarted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Without the logs the start time is all that can be said."""
    _logs(tmp_path)
    (tmp_path / ".lody" / "logs" / "2026-12-08.log").write_bytes(b"")
    (tmp_path / ".lody" / "logs" / "2026-12-07.log.gz").write_bytes(b"not gzip")
    _journal(monkeypatch)
    row = report_api.render(_today(tmp_path, TODAY + 1))
    assert "worker started with the daemon" not in row, row


def test_a_complete_scan_without_restarts_says_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Silence would look the same as not having looked."""
    _logs(tmp_path, _line(TODAY, STARTED))
    _journal(monkeypatch)
    row = report_api.render(_today(tmp_path, TODAY + 1))
    assert "(0 restarts today)" in row, row


def test_a_kill_during_a_heap_restart_is_named(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The announcement does not explain away a kill before the exit."""
    crash = _utc(8, 12, 0)
    lines = (_line(crash - 30, HEAP), _line(crash, CRASH.format("signal")))
    _logs(tmp_path, *lines)
    _journal(monkeypatch, crash - 2)
    row = report_api.render(_observe(_tree(tmp_path, crash + 1)))
    assert "13:00 OOM kill during heap restart)" in row, row


@pytest.mark.parametrize("state", ["active", "failed"])
def test_the_row_and_json_give_the_same_daemon_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, state: str
) -> None:
    """Both read the unit's own start, whether or not a process still runs."""
    _logs(tmp_path)
    _journal(monkeypatch)
    observed = _today(tmp_path, TODAY + 1, state)
    assert report_api.render(observed).startswith(f"daemon started {TODAY_TEXT}; "), (
        "the row"
    )
    assert report_api.as_json(observed)["daemon_started"] == (
        "2026-12-08T10:00:00+01:00"
    ), "the same moment"


@pytest.mark.parametrize(
    "journal",
    [(False, None), (True, "unavailable")],
    ids=["whole", "failed"],
)
def test_json_names_the_oom_journal_gap(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, journal: tuple[bool, str | None]
) -> None:
    """A consumer must be able to tell missing evidence from none."""
    failed, gap = journal
    _logs(tmp_path, _line(_utc(8, 12, 0), CRASH.format("signal")))
    _journal(monkeypatch, failed=failed)
    observed = _observe(_tree(tmp_path))
    assert report_api.as_json(observed)["oom_journal_gap"] == gap, "the gap"


def test_an_observation_reads_only_what_it_is_given(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The injected journal reader is the only command, and ``now`` the clock."""
    crash = _utc(8, 12, 0)
    _logs(tmp_path, _line(crash, CRASH.format("signal")))
    asked: list[list[str]] = []

    def read_journal(argv: list[str], _timeout: float) -> str:
        """Record the read and return the kill."""
        asked.append(argv)
        return "\n".join((_reloaded(DAEMON_START), _record(crash - 2)))

    def refuse(*_args: object) -> typ.NoReturn:
        """Fail on a command or a clock reading."""
        msg = "not injected"
        raise AssertionError(msg)

    monkeypatch.setattr(command_api, "run_probe", refuse)
    monkeypatch.setattr(instance_api, "time", _LocalTimeOnly(refuse))
    sources = instance_api.Sources(
        instance_api.Processes(_tree(tmp_path)),
        instance_api.Logs(tmp_path / ".lody" / "logs"),
        read_journal,
    )
    observed = instance_api.observe(UNIT, 3, sources, instance_api.Moment(NOW))
    causes = [item.cause for item in observed.restarts or ()]
    assert causes == [events_api.Cause.OOM_KILL], "read"
    assert asked == [command_api.LODY_OOM_JOURNAL], "one read, through the reader"


def _state(*roots: Path) -> dict[str, tuple[str, int, bytes, int]]:
    """Record every entry's kind, size, contents and modification time."""
    found = {}
    for path in (entry for root in roots for entry in (root, *root.rglob("*"))):
        status = path.lstat()
        if path.is_symlink():
            kind, content = "link", os.fsencode(path.readlink())
        elif path.is_dir():
            kind, content = "directory", b""
        else:
            kind, content = "file", path.read_bytes()
        found[str(path)] = (kind, status.st_size, content, status.st_mtime_ns)
    return found


def test_observing_changes_nothing_that_it_reads(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The logs, process tree and cgroup are as they were, and only reads ran."""
    crash = _utc(8, 12, 0)
    _logs(tmp_path, _line(crash, CRASH.format("signal")))
    logs = tmp_path / ".lody" / "logs"
    older = _line(_utc(8, 9, 0), CRASH.format("1"))
    (logs / "2026-12-07.log.gz").write_bytes(gzip.compress(older.encode()))
    proc = _tree(tmp_path)
    cgroup = tmp_path / "cgroup"
    cgroup.mkdir()
    (cgroup / "memory.events").write_text("oom_kill 2\n", encoding="utf-8")
    monkeypatch.setattr(instance_api.unit_api, "cgroup", lambda _unit: cgroup)
    asked: list[list[str]] = []

    def read_journal(argv: list[str], _timeout: float) -> str:
        """Record the read and return a kill."""
        asked.append(argv)
        return "\n".join((_reloaded(DAEMON_START), _record(crash - 2)))

    monkeypatch.setattr(
        command_api, "run_probe", mock.Mock(side_effect=AssertionError("ran"))
    )
    sources = instance_api.Sources(
        instance_api.Processes(proc, TICKS), instance_api.Logs(logs), read_journal
    )
    before = _state(logs, proc, cgroup)

    assert sources.counter.oom_kills(UNIT) == 2, "the cgroup was read"
    observed = instance_api.observe(UNIT, 3, sources, instance_api.Moment(NOW))

    assert observed.worker is not None, "the process tree was read"
    assert observed.restarts, "the logs were read"
    assert _state(logs, proc, cgroup) == before, "nothing was changed"
    assert asked == [command_api.LODY_OOM_JOURNAL], "the one injected read"


class _LocalTimeOnly:
    """The ``time`` module without its readings of the present."""

    def __init__(self, refuse: cabc.Callable[..., typ.NoReturn]) -> None:
        """Refuse the present and pass local time through."""
        self.time = refuse
        self.localtime, self.mktime = time.localtime, time.mktime
        self.strptime, self.tzname = time.strptime, time.tzname
