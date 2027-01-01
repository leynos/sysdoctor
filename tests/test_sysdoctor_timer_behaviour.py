"""Run the timer row scenarios through the ``sysdoctor`` command.

Only what reaches the host is stubbed. The service manager and the journal are
stood in for at ``subprocess.run``, so the command allowlist judges each vector.
"""

import json
import subprocess  # ruff: ignore[suspicious-subprocess-import] - only its result type; no process runs.
import sys
import types
from pathlib import Path  # ruff: ignore[typing-only-standard-library-import] - pytest-bdd resolves step annotations at run time.

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

import sysdoctor.command as command_api
import sysdoctor.dashboard as dashboard_api
import sysdoctor.procfs as procfs_api
import sysdoctor.rows as rows_api

scenarios("features/timer_rows.feature")

SWEEP = "stale-scratch-sweep"
PRUNE = "uv-cache-prune"
RUN = "0f" * 16
WHEN = "Fri 2027-01-01 03:00:05 UTC"


def _installed() -> dict[str, dict[str, str]]:
    """Describe both timers after a successful run."""
    service = {
        "LoadState": "loaded",
        "ActiveState": "inactive",
        "Result": "success",
        "ExecMainStatus": "0",
        "ExecMainExitTimestamp": WHEN,
        "InvocationID": RUN,
    }
    timer = {
        "LoadState": "loaded",
        "ActiveState": "active",
        "SubState": "waiting",
        "UnitFileState": "enabled",
        "LastTriggerUSec": WHEN,
    }
    return {
        f"{stem}.{kind}": dict(parts)
        for stem in (SWEEP, PRUNE)
        for kind, parts in (("service", service), ("timer", timer))
    }


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> types.SimpleNamespace:
    """Stand in for the host: a user manager and the sweep's journal."""
    state = types.SimpleNamespace(units={}, summaries=[])

    def run(argv: list[str], **_options: object) -> subprocess.CompletedProcess[str]:
        """Answer the unit query and the sweep's journal read; nothing else."""
        reply = ""
        if argv[:3] == ["systemctl", "--user", "show"]:
            reply = "\n\n".join(
                "\n".join([f"Id={name}", *(f"{k}={v}" for k, v in unit.items())])
                for name, unit in state.units.items()
                if name in argv
            )
        elif argv == command_api.SWEEP_JOURNAL:
            reply = "\n".join(
                json.dumps({
                    "__REALTIME_TIMESTAMP": "1",
                    "_SYSTEMD_INVOCATION_ID": RUN,
                    "MESSAGE": summary,
                })
                for summary in state.summaries
            )
        return subprocess.CompletedProcess(argv, 0 if reply else 1, reply, "")

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(command_api.subprocess, "run", run)
    monkeypatch.setattr(procfs_api, "read", lambda _path: "")
    unread = (
        (dashboard_api.cargo_api, "cargo_cache_snapshot", {}),
        (dashboard_api.buildlimits_api, "buildlimits_snapshot", {"assessments": {}}),
        (dashboard_api.mold_api, "mold_sample", "not sampled"),
        (rows_api.lody_api, "lody_memory", "not read"),
        (rows_api.agents_api, "agent_rows", []),
        (rows_api.companions_api, "cargo_locks", "not read"),
        (rows_api, "disk_rows", []),
    )
    for module, name, answer in unread:
        monkeypatch.setattr(module, name, lambda *_args, _answer=answer: _answer)
    return state


@given("both timers are installed and their last runs succeeded")
def both_installed(host: types.SimpleNamespace) -> None:
    """Report both pairs of units as healthy."""
    host.units = _installed()


@given("neither timer is installed")
def neither_installed(host: types.SimpleNamespace) -> None:
    """Report every unit as not found."""
    host.units = {name: {"LoadState": "not-found"} for name in _installed()}


@given("the sweep's service failed with exit status 1")
def sweep_failed(host: types.SimpleNamespace) -> None:
    """Fail the sweep's last run."""
    host.units[f"{SWEEP}.service"] |= {
        "ActiveState": "failed",
        "Result": "exit-code",
        "ExecMainStatus": "1",
    }
    host.summaries.append("would remove 1 directories, about 1 bytes; kept 0")


@given(parsers.parse('the sweep\'s last run reported "{summary}"'))
def sweep_reported(host: types.SimpleNamespace, summary: str) -> None:
    """Journal the run's own summary."""
    host.summaries.append(summary)


@when("the dashboard is run", target_fixture="outputs")
def run_dashboard(
    host: types.SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> dict[str, dict[str, str]]:
    """Run the command for the table and again for JSON, and read both."""
    del host  # Set up before the command runs.
    printed = []
    for options in ((), ("--json",)):
        argv = ["sysdoctor", "--sample", "0.05", "--width", "500", *options]
        monkeypatch.setattr(sys, "argv", argv)
        assert dashboard_api.main() == 0, "the command succeeds"
        printed.append(capsys.readouterr().out)
    labels = ("Scratch sweep", "uv cache prune")
    table = {
        label: line.removeprefix(label).strip()
        for line in printed[0].splitlines()
        for label in labels
        if line.startswith(label)
    }
    assessments = json.loads(printed[1])["assessments"]
    return {"table": table, "JSON": {label: assessments[label] for label in labels}}


@then(parsers.parse('the "{label}" row starts "{start}"'))
def row_starts(outputs: dict[str, dict[str, str]], label: str, start: str) -> None:
    """Check the state in both outputs; the table trims a trailing space."""
    for output, rows in outputs.items():
        assert rows[label].startswith(start.rstrip()), f"{output}: {rows[label]}"


@then(parsers.parse('the "{label}" row mentions "{text}"'))
def row_mentions(outputs: dict[str, dict[str, str]], label: str, text: str) -> None:
    """Check for the note in both outputs."""
    for output, rows in outputs.items():
        assert text in rows[label], f"{output}: {rows[label]}"


@then("no row mentions a dry run")
def no_dry_run(outputs: dict[str, dict[str, str]]) -> None:
    """Check that a real or failed run is not called dry."""
    for output, rows in outputs.items():
        assert all("dry run" not in row for row in rows.values()), f"{output}: {rows}"
