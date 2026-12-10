"""Keep the sysdoctor CodeGraph probes on the dedicated system engine.

Exercise service and journal behaviour in the package's modules.
"""

import json
import typing as typ

import pytest

import sysdoctor.activity as activity_api
import sysdoctor.command as command_api
import sysdoctor.host as host_api
import sysdoctor.units as units_api

if typ.TYPE_CHECKING:
    from pathlib import Path

ENGINE = "codegraph-engine.service"


@pytest.mark.parametrize("failed_scope", [None, "user", "system"])
def test_service_scopes_fail_independently(
    monkeypatch: pytest.MonkeyPatch, failed_scope: str | None
) -> None:
    """Use system engine properties without losing healthy rows on probe failure."""
    calls = []

    def probe(argv: list[str], _timeout: float) -> tuple[int, str]:
        """Emulate the retired user unit beside a healthy system engine."""
        calls.append(argv)
        scope = "user" if "--user" in argv else "system"
        if scope == failed_scope:
            return 1, ""
        if scope == "system":
            assert ENGINE in argv, "The system probe must read the dedicated engine"
            assert "lody-daemon.service" not in argv, (
                "Owner units belong to the user manager"
            )
            return 0, f"Id={ENGINE}\nActiveState=active\nMainPID=5678\n"
        assert ENGINE not in argv, "The user manager does not supervise the engine"
        assert "codegraph-daemon.service" not in argv, (
            "The retired unit must not be probed"
        )
        return 0, "Id=lody-daemon.service\nActiveState=active\nMainPID=1234\n"

    monkeypatch.setattr(command_api, "command", probe)
    units = host_api.services(3)
    assert len(calls) == 2, "Both managers need an independent bounded probe"
    if failed_scope != "system":
        assert units[ENGINE]["MainPID"] == "5678", "Retain the healthy system probe"
    else:
        assert ENGINE not in units, "A failed system probe supplies no engine evidence"
    if failed_scope != "user":
        assert units["lody-daemon.service"]["MainPID"] == "1234", (
            "Retain the healthy user probe"
        )
    else:
        assert "lody-daemon.service" not in units, (
            "A failed user probe supplies no Lody evidence"
        )


@pytest.mark.parametrize("binary_message", [False, True])
@pytest.mark.parametrize(
    "event",
    [
        "Indexed 12 files",
        "Re-embedded 12 symbols",
        "[QueryEngine] Embedded 160/12288 symbols",
        "Indexing workspace: [Lody worktree]",
    ],
)
def test_activity_reads_system_engine_journal(
    monkeypatch: pytest.MonkeyPatch, *, binary_message: bool, event: str
) -> None:
    """Recognize engine indexing in text and journalctl's byte-array encoding."""
    message = f"\x1b[32m{event}\x1b[0m"
    record = {"MESSAGE": list(message.encode()) if binary_message else message}

    def probe(argv: list[str], _timeout: float) -> tuple[int, str, bool]:
        """Refuse the retired user journal even when it contains no activity."""
        assert argv[:4] == ["sudo", "-n", "--", "/usr/bin/journalctl"], (
            "Use only the fixed non-interactive journal read permission"
        )
        assert "--user" not in argv, "Engine logs belong to the system journal"
        assert "--system" in argv, (
            "Explicit scope must expose denied system-journal access"
        )
        assert argv[argv.index("-u") + 1] == ENGINE, (
            "Read only the dedicated engine journal"
        )
        return 0, json.dumps(record), False

    monkeypatch.setattr(command_api, "run_probe", probe)
    assert activity_api.indexing(3) == "indexing activity recorded in last 5m", (
        "Recognize valid engine activity"
    )


@pytest.mark.parametrize(
    ("probe_result", "expected"),
    [
        ((1, "", False), "no indexing activity in sampled journal tail"),
        ((1, "", True), "indexing activity unavailable"),
        ((-1, "", False), "indexing activity unavailable"),
        ((0, "", True), "indexing activity unavailable"),
        (
            (0, '{"MESSAGE":"Engine listening"}', False),
            "no indexing activity in sampled journal tail",
        ),
    ],
    ids=["empty-journal", "permission-denied", "timeout", "partial-access", "quiet"],
)
def test_activity_distinguishes_missing_evidence_from_probe_failure(
    monkeypatch: pytest.MonkeyPatch,
    probe_result: tuple[int, str, bool],
    expected: str,
) -> None:
    """A denied system journal must not masquerade as a quiet engine."""
    monkeypatch.setattr(command_api, "run_probe", lambda *_args: probe_result)
    assert activity_api.indexing(3) == expected, (
        "Distinguish quiet evidence from a failed probe"
    )


def test_engine_row_uses_system_cgroup_limits_and_events(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Show the dedicated engine's limits and OOM counters, preserving headroom."""
    (tmp_path / "memory.events").write_text("high 2\noom 1\noom_kill 1\n")
    (tmp_path / "pids.events").write_text("max 3\n")
    unit = {
        "Id": ENGINE,
        "ActiveState": "active",
        "MemoryCurrent": str(1024**3),
        "MemoryHigh": str(6 * 1024**3),
        "MemoryMax": str(8 * 1024**3),
        "TasksCurrent": "12",
        "TasksMax": "512",
        "ControlGroup": "/system.slice/codegraph-engine.service",
    }

    def cgroup(properties: dict[str, str]) -> Path:
        """Use synthetic counters only for the dedicated engine's cgroup."""
        assert properties["ControlGroup"] == "/system.slice/codegraph-engine.service", (
            "Use the engine cgroup"
        )
        return tmp_path

    monkeypatch.setattr(units_api, "cgroup", cgroup)
    row = units_api.service_row(unit)
    assert row == (
        "active; memory 1.0 GiB, high/max 6.0 GiB/8.0 GiB; tasks 12/512; "
        "events: throttle=2, task-hit=3, OOM=1, OOM-kill=1"
    ), "Show limits and event counters from the dedicated engine's cgroup"


def test_activity_skips_malformed_records_before_valid_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Malformed journal records cannot hide a later re-embedding event."""
    output = "\n".join([
        json.dumps({"MESSAGE": "Re-embedded 12 symbols"}),
        "not-json",
        "[]",
        json.dumps({"MESSAGE": [256]}),
        json.dumps({"MESSAGE": [None]}),
    ])
    monkeypatch.setattr(command_api, "run_probe", lambda *_args: (0, output, False))
    assert activity_api.indexing(3) == "indexing activity recorded in last 5m", (
        "Recognize valid engine activity"
    )


def test_indexing_probe_issues_one_exact_unit_scoped_sudo_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Run only the command a unit-only sudoers grant can match exactly."""
    calls: list[list[str]] = []

    def probe(argv: list[str], _timeout: float) -> tuple[int, str, bool]:
        """Capture the read without invoking sudo or a real journal."""
        calls.append(argv)
        return 1, "", True

    monkeypatch.setattr(command_api, "run_probe", probe)
    activity_api.indexing(3)

    assert len(calls) == 1, "There must be exactly one bounded journal probe"
    command = calls[0]
    assert command[:3] == ["sudo", "-n", "--"], "Never prompt or interpret shell input"
    assert command[3] == "/usr/bin/journalctl", "Grant one absolute executable path"
    assert command[4:7] == ["--system", "-u", ENGINE], "Read only the engine unit"
    assert "*" not in " ".join(command), "Wildcards would broaden journal access"
    assert command == command_api.ENGINE_JOURNAL, "Callers cannot widen the vector"
