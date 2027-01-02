"""Keep dashboard rendering and machine-readable Cargo observations aligned."""

import json
import sys

import pytest

import sysdoctor.buildlimits_snapshot as buildlimits_snapshot_api
import sysdoctor.cargo_snapshot as cargo_snapshot_api
import sysdoctor.command as command_api
import sysdoctor.companions as companions_api
import sysdoctor.dashboard as dashboard_api
import sysdoctor.lody_instance as instance_api


def _snapshot() -> dict:
    """Provide known queue and sampling observations without host dependencies."""
    return {
        "version": 1,
        "status": "ok",
        "state_status": "ok",
        "duration_kind": "sampled_wait_span",
        "locks": [
            {
                "name": ".package-cache",
                "status": "ok",
                "shared_holders": 0,
                "exclusive_holders": 1,
                "queue_depth": 3,
                "oldest_observed_wait_seconds": 12.5,
            }
        ],
    }


def test_dashboard_describes_observation_span() -> None:
    """Display a sampled span without presenting process age or exact latency."""
    rendered = companions_api.cargo_locks(_snapshot())
    assert "queue 3" in rendered, "Dashboard must display the current queue"
    assert "oldest observed span 12.5s" in rendered, "Label sampled age honestly"
    snapshot = _snapshot()
    snapshot["locks"][0].update(queue_depth=None, status="unavailable")
    assert "unavailable" in companions_api.cargo_locks(snapshot), (
        "Unknown visibility must not render an empty queue"
    )


def test_json_retains_structured_cargo_snapshot(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Retain numeric telemetry alongside compatible assessment strings."""
    snapshot = _snapshot()
    monkeypatch.setattr(sys, "argv", ["sysdoctor", "--json"])
    monkeypatch.setattr(
        cargo_snapshot_api, "cargo_cache_snapshot", lambda _timeout: snapshot
    )
    monkeypatch.setattr(
        buildlimits_snapshot_api, "buildlimits_snapshot", lambda _timeout: {}
    )
    monkeypatch.setattr(
        dashboard_api,
        "dashboard",
        lambda _args, snapshots, _counter, _observe: (
            [("Cargo cache", companions_api.cargo_locks(snapshots.cargo_cache))],
            instance_api.Instance(),
        ),
    )
    assert dashboard_api.main() == 0, "JSON rendering must succeed without host probes"
    output = json.loads(capsys.readouterr().out)
    assert output["cargo_cache"] == snapshot, "Structured types must remain intact"
    assert "queue 3" in output["assessments"]["Cargo cache"], (
        "The human assessment must derive from the same snapshot"
    )


@pytest.mark.parametrize(
    "output", ["not-json", "null", '{"version":1,"locks":"bad"}', '{"version":2}']
)
def test_invalid_companion_output_is_unavailable(
    monkeypatch: pytest.MonkeyPatch, output: str
) -> None:
    """A failed sampler must leave the dashboard usable with unknown visibility."""
    monkeypatch.setattr(command_api, "command", lambda _argv, _timeout: (0, output))
    snapshot = cargo_snapshot_api.cargo_cache_snapshot(3)
    assert snapshot["status"] == "unavailable", "Reject malformed companion output"
    assert "Unavailable" in companions_api.cargo_locks(snapshot), (
        "Render the failure safely"
    )


@pytest.mark.parametrize("exit_code", [0, 1])
def test_companion_snapshot_requires_successful_exit(
    monkeypatch: pytest.MonkeyPatch, exit_code: int
) -> None:
    """Accept usable companion data only when the probe completed successfully."""
    snapshot = _snapshot()
    snapshot["locks"].append({**snapshot["locks"][0], "name": ".package-cache-mutate"})
    monkeypatch.setattr(
        command_api,
        "command",
        lambda _argv, _timeout: (exit_code, json.dumps(snapshot)),
    )
    result = cargo_snapshot_api.cargo_cache_snapshot(3)
    if exit_code:
        assert result["status"] == "unavailable", (
            "Failed probes cannot supply observations"
        )
    else:
        assert result == snapshot, (
            "A valid successful companion result must reach the dashboard"
        )
