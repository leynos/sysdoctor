"""Keep buildlimits assessments and structured dashboard telemetry aligned."""

import json
import sys

import pytest

import sysdoctor.buildlimits_snapshot as buildlimits_snapshot_api
import sysdoctor.cargo_snapshot as cargo_snapshot_api
import sysdoctor.command as command_api
import sysdoctor.dashboard as dashboard_api
import sysdoctor.lody_instance as instance_api
import sysdoctor.lody_report as report_api


def _snapshot() -> dict:
    """Model healthy supervision whose admission is blocked by retained drains."""
    return {
        "version": 1,
        "live": {
            "status": "ok",
            "exit_code": 0,
            "data": {
                "healthy": True,
                "capacity": 4,
                "held": 4,
                "admission": {"state": "blocked", "ready": False, "queued": 9},
            },
            "error": None,
        },
        "metrics": {
            "status": "stale",
            "age_seconds": 75.0,
            "collected_at": 1000.0,
            "error": "timeout",
            "report": {"records": 10, "truncated": True},
        },
        "assessments": {
            "Compile admission": "Healthy; blocked; 4/4 slots; 9 queued",
            "Compile history": "Stale 75s; TRUNCATED",
        },
    }


def test_companion_snapshot_preserves_blocked_admission_and_stale_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Structured readiness must survive without relying on a text status prefix."""
    snapshot = _snapshot()
    invocations = []

    def probe(argv: list[str], timeout: float) -> tuple[int, str]:
        """Return the companion protocol while recording the bounded invocation."""
        invocations.append((argv, timeout))
        return 0, json.dumps(snapshot)

    monkeypatch.setattr(command_api, "command", probe)
    result = buildlimits_snapshot_api.buildlimits_snapshot(3)
    assert result == snapshot, "Keep readiness and cache provenance intact"
    assert "--json" in invocations[0][0], "Request the structured companion protocol"
    assert "--timeout" in invocations[0][0], "Bound the companion's child probes"
    assert invocations[0][1] <= 7, "Bound both sequential probes and process overhead"


def test_json_includes_the_same_buildlimits_snapshot_as_the_assessments(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Expose numeric readiness and history freshness alongside the human rows."""
    snapshot = _snapshot()
    observed = instance_api.Instance(worker=200)
    monkeypatch.setattr(sys, "argv", ["sysdoctor", "--json"])
    monkeypatch.setattr(cargo_snapshot_api, "cargo_cache_snapshot", lambda _timeout: {})
    monkeypatch.setattr(
        buildlimits_snapshot_api, "buildlimits_snapshot", lambda _timeout: snapshot
    )
    monkeypatch.setattr(
        dashboard_api,
        "dashboard",
        lambda _args, snapshots, _counter, _observe: (
            list(snapshots.buildlimits["assessments"].items()),
            observed,
        ),
    )
    assert dashboard_api.main() == 0, "A blocked snapshot is valid diagnostic output"
    output = json.loads(capsys.readouterr().out)
    keys = {"timestamp", "assessments", "cargo_cache", "buildlimits", "lody"}
    assert set(output) == keys, (
        "the agent-state rows add no structured keys to the JSON"
    )
    assert output["lody"] == report_api.as_json(observed), "Present the observation"
    assert output["buildlimits"] == snapshot, "Preserve structured telemetry types"
    assert output["assessments"] == snapshot["assessments"], (
        "Human assessments must derive from the same collected snapshot"
    )


@pytest.mark.parametrize("invalid", ["not-json", "null", "[]", '{"version":2}'])
def test_invalid_companion_output_reports_unavailable(
    monkeypatch: pytest.MonkeyPatch, invalid: str
) -> None:
    """Missing or incompatible companion data must leave the dashboard usable."""
    monkeypatch.setattr(command_api, "command", lambda _argv, _timeout: (0, invalid))
    result = buildlimits_snapshot_api.buildlimits_snapshot(3)
    assert result["live"]["status"] == "unavailable", "Reject incompatible snapshots"
    assert "Unavailable" in result["assessments"]["Compile admission"], (
        "Report unknown visibility rather than healthy or zero load"
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("version", True),
        ("live", None),
        ("metrics", []),
        ("assessments", {"Compile admission": None}),
        ("assessments", {}),
    ],
)
def test_incomplete_snapshot_cannot_be_treated_as_available(
    monkeypatch: pytest.MonkeyPatch, field: str, value: object
) -> None:
    """A valid envelope is required before its assessments reach the dashboard."""
    snapshot = _snapshot()
    snapshot[field] = value
    monkeypatch.setattr(
        command_api, "command", lambda _argv, _timeout: (0, json.dumps(snapshot))
    )
    result = buildlimits_snapshot_api.buildlimits_snapshot(3)
    assert result["live"]["status"] == "unavailable", "Reject malformed envelope fields"


def test_failed_companion_is_not_accepted_even_with_valid_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A helper failure differs from an unhealthy supervisor encoded in its data."""
    monkeypatch.setattr(
        command_api, "command", lambda _argv, _timeout: (1, json.dumps(_snapshot()))
    )
    result = buildlimits_snapshot_api.buildlimits_snapshot(3)
    assert result["live"]["status"] == "unavailable", "Do not conceal helper failures"
