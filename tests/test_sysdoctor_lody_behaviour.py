"""Run the Lody instance scenarios through the ``sysdoctor`` command.

The logs and the process tree are fixtures. Only what reaches the host is
stubbed: the service manager and journal commands, the clock's one reading, and
the rows that sample this machine.
"""

import datetime as dt
import io
import json
import os
import subprocess  # ruff: ignore[suspicious-subprocess-import] - replaced to show that nothing starts.
import sys
import time
import types
import typing as typ
from pathlib import Path  # ruff: ignore[typing-only-standard-library-import] - pytest-bdd resolves step annotations at run time.
from unittest import mock

import pytest
from pytest_bdd import given, parsers, scenarios, then, when
from test_sysdoctor_lody_instance import (
    CRASH,
    NOW,
    SPAWNED,
    STARTED,
    _line,
    _logs,
    _record,
    _reloaded,
    _tree,
    _utc,
    fixed_clock,
    restored_zone,
)
from test_sysdoctor_lody_runner import RUNNER_PID, WORKER_PID

import sysdoctor.command as command_api
import sysdoctor.dashboard as dashboard_api
import sysdoctor.lody_events as events_api
import sysdoctor.lody_instance as instance_api
import sysdoctor.lody_report as report_api
import sysdoctor.lody_restarts as restarts_api
import sysdoctor.procfs as procfs_api
import sysdoctor.rows as rows_api

if typ.TYPE_CHECKING:
    from syrupy.assertion import SnapshotAssertion

__all__ = ["fixed_clock", "restored_zone"]

pytestmark = pytest.mark.usefixtures(fixed_clock.__name__)

scenarios("features/lody_instance.feature")

DAEMON_TEXT = "Tue 2026-12-08 10:00:00 CET"
DAEMON_STARTED = _utc(8, 9, 0)
CRASHED_AT = _utc(8, 12, 0)
UNIT_SHOWN = "\n".join((
    "Id=lody-daemon.service",
    "ActiveState=active",
    f"MainPID={RUNNER_PID}",
    f"ExecMainStartTimestamp={DAEMON_TEXT}",
))


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> types.SimpleNamespace:
    """Stand in for the host: a home, a process tree and a journal."""
    journal: list[str] = []

    def probe(argv: list[str], _timeout: float) -> tuple[int, str, bool]:
        """Answer the unit query; refuse everything else."""
        if argv[:3] == ["systemctl", "--user", "show"]:
            return 0, UNIT_SHOWN, False
        return 1, "", True

    real_read = procfs_api.read

    def read(path: Path) -> str:
        """Read the fixtures, and nothing of this host's."""
        return real_read(path) if path.is_relative_to(tmp_path) else ""

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(command_api, "run_probe", probe)
    monkeypatch.setattr(procfs_api, "read", read)
    stubs = (
        (dashboard_api.cargo_api, "cargo_cache_snapshot", {}),
        (dashboard_api.buildlimits_api, "buildlimits_snapshot", {"assessments": {}}),
        (dashboard_api.mold_api, "mold_sample", "not sampled"),
        (rows_api.lody_api, "lody_memory", "not read"),
        (rows_api.agents_api, "agent_rows", []),
        (rows_api.companions_api, "cargo_locks", "not read"),
        (rows_api, "disk_rows", []),
    )
    for module, name, answer in stubs:
        monkeypatch.setattr(module, name, lambda *_args, _answer=answer: _answer)
    return types.SimpleNamespace(home=tmp_path, journal=journal, proc=None)


@given("the daemon started this morning and its runner has a worker")
def running_daemon(host: types.SimpleNamespace) -> None:
    """Build the runner and a worker started just after the crash."""
    host.proc = _tree(host.home, CRASHED_AT + 1)


@given("today's log records a crash that the journal shows was an OOM kill")
def crash_and_kill(host: types.SimpleNamespace) -> None:
    """Log the launch and the crash, and journal the kill before it."""
    _logs(
        host.home,
        _line(DAEMON_STARTED + 1, STARTED),
        _line(CRASHED_AT, CRASH.format("signal")),
    )
    host.journal.extend((_reloaded(DAEMON_STARTED), _record(CRASHED_AT - 2)))


@given("the daemon started this morning and its runner has no worker")
def idle_runner(host: types.SimpleNamespace) -> None:
    """Build the runner alone, as between two workers."""
    host.proc = _tree(host.home, None)


@given("today's log records only a worker's start")
def only_a_start(host: types.SimpleNamespace) -> None:
    """Log the daemon's first worker and nothing after it."""
    _logs(host.home, _line(DAEMON_STARTED + 1, STARTED))


@given("today's log records two crashes beside two notices and no reload record")
def two_notices(host: types.SimpleNamespace) -> None:
    """Journal two notices that could each be a reload's repeat."""
    again = CRASHED_AT + 60
    _logs(
        host.home,
        _line(CRASHED_AT, CRASH.format("signal")),
        _line(CRASHED_AT + 1, SPAWNED),
        _line(again, CRASH.format("signal")),
    )
    host.journal.extend((_record(CRASHED_AT - 2), _record(again - 2)))


@given("there is no log for today")
def no_log(host: types.SimpleNamespace) -> None:
    """Leave the log directory empty."""
    (host.home / ".lody" / "logs").mkdir(parents=True)


def _ports(host: types.SimpleNamespace) -> instance_api.Sources:
    """Read the fixture process tree, logs and journal at a fixed time."""

    def read_journal(argv: list[str], _timeout: float) -> str:
        """Answer the two journal reads."""
        if argv == command_api.LODY_OOM_JOURNAL:
            return "\n".join(host.journal)
        # This boot holds no record of a reload.
        assert argv == command_api.LODY_RELOAD_CHECK, argv
        return ""

    return instance_api.Sources(
        instance_api.Processes(host.proc),
        instance_api.Logs(host.home / ".lody" / "logs"),
        read_journal,
        instance_api.Counter(clock=lambda: NOW),
    )


def _command(
    host: types.SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *options: str,
) -> str:
    """Run ``sysdoctor`` wide enough that no row wraps."""
    argv = ["sysdoctor", "--sample", "0.05", "--width", "500", *options]
    monkeypatch.setattr(sys, "argv", argv)
    assert dashboard_api.main(_ports(host)) == 0, "the command succeeds"
    return capsys.readouterr().out


@when("the dashboard command prints its table", target_fixture="row")
def print_table(
    host: types.SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> str:
    """Pick the instance row out of the printed table."""
    table = _command(host, monkeypatch, capsys)
    (row,) = (line for line in table.splitlines() if line.startswith("Lody instance"))
    return row


@when("the dashboard command prints JSON", target_fixture="lody")
def print_json(
    host: types.SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> dict:
    """Take the ``lody`` object of the JSON output."""
    return json.loads(_command(host, monkeypatch, capsys, "--json"))["lody"]


@then("the instance row gives the daemon's start and the replacement's")
def row_starts(row: str) -> None:
    """Check that the unit's start leads, then the running worker's."""
    assert f"daemon started {DAEMON_TEXT}; " in row, row
    assert "; worker started Tue 2026-12-08 13:00:01 CET " in row, row


@then(parsers.parse("the instance row counts 1 restart today at {clock} for {cause}"))
def row_counts(row: str, clock: str, cause: str) -> None:
    """Check the count and the cause on the row."""
    assert f"(1 restart today: {clock} {cause.removeprefix('an ')})" in row, row


@then("the instance row says the restarts today are unavailable")
def row_unavailable(row: str) -> None:
    """No log is not the same as no restart."""
    assert "restarts today unavailable" in row, row


@then("the instance row says the worker is not running")
def row_idle(row: str) -> None:
    """Keep the restart count beside the missing worker."""
    assert "; worker not running (0 restarts today); " in row, row


@then("the instance row says the OOM journal cannot tell")
def row_cannot_tell(row: str) -> None:
    """Show the crashes as reported, and why no kill is named."""
    gap = "OOM journal cannot tell: no reload record"
    assert f"13:00 signal, 13:01 signal; {gap})" in row, row
    assert "OOM kill" not in row, row


@then("the lody object gives the daemon's start and the worker")
def json_starts(lody: dict) -> None:
    """Check the times, local with their offset."""
    started = dt.datetime.fromisoformat(lody["daemon_started"]).timestamp()
    assert started == DAEMON_STARTED, lody
    assert lody["worker"]["pid"] == int(WORKER_PID), lody
    assert lody["oom_journal_gap"] is None, lody


@then(parsers.parse("it lists 1 complete restart at {clock} for {cause}"))
def json_lists(lody: dict, clock: str, cause: str) -> None:
    """Check that the list carries the row's restart."""
    assert lody["worker"]["restarts"] == [
        {"at": f"2026-12-08T{clock}:00+01:00", "cause": cause.removeprefix("an ")}
    ], lody
    assert lody["worker"]["restarts_complete"] is True, lody


@then("the lody object gives null restarts and does not call them complete")
def json_unavailable(lody: dict) -> None:
    """Keep a missing log from reading as an empty list."""
    assert lody["worker"]["restarts"] is None, lody
    assert lody["worker"]["restarts_complete"] is False, lody


def _no_terminal(*_args: object) -> typ.NoReturn:
    """Behave as when output is not a terminal."""
    raise OSError


def test_the_whole_table_at_the_default_width(
    host: types.SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    snapshot: SnapshotAssertion,
) -> None:
    """Snapshot every row, to show how the instance row wraps among them."""
    running_daemon(host)
    crash_and_kill(host)
    monkeypatch.delenv("COLUMNS", raising=False)
    monkeypatch.setattr(os, "get_terminal_size", _no_terminal)
    monkeypatch.setattr(os, "cpu_count", lambda: 8)
    monkeypatch.setattr(sys, "argv", ["sysdoctor", "--sample", "0.05"])
    assert dashboard_api.main(_ports(host)) == 0, "the command succeeds"
    # The heading carries the moment of the run, which no fixture fixes.
    _heading, table = capsys.readouterr().out.split("\n", 1)
    assert table == snapshot, "the dashboard wraps at the default width"


def test_the_report_words_an_observation_and_reads_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``render`` and ``as_json`` open no file, start nothing and read no clock."""
    instance = instance_api.Instance(
        "Tue 2026-12-08 10:00:00 CET",
        daemon_started=DAEMON_STARTED,
        worker=200,
        worker_started=DAEMON_STARTED,
        restarts=(restarts_api.Restart(CRASHED_AT, events_api.Cause.SIGNAL),),
    )

    refuse = mock.Mock(side_effect=AssertionError("the report looked outside"))
    with monkeypatch.context() as patch:
        patch.setattr(io, "open", refuse)
        patch.setattr(os, "scandir", refuse)
        patch.setattr(subprocess, "Popen", refuse)
        patch.setattr(time, "time", refuse)
        patch.setattr(time, "monotonic", refuse)
        row = report_api.render(instance)
        document = report_api.as_json(instance)
    assert "signal" in row, row
    assert document["worker"]["pid"] == 200, document
