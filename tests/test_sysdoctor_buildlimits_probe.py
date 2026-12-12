"""Keep live status failures and companion CLI output explicit."""

import json
import subprocess  # ruff: ignore[suspicious-subprocess-import] - tests exercise the fixed read-only process boundary.
import sys
import typing as typ

import pytest
from test_sysdoctor_buildlimits_cache import (
    METRICS,
    STATUS,
    _completed,
    _Probes,
)
from test_sysdoctor_buildlimits_cache import (
    clock as clock,
)
from test_sysdoctor_buildlimits_cache import (
    companion as companion,
)
from test_sysdoctor_buildlimits_cache import (
    probes as probes,
)

if typ.TYPE_CHECKING:
    import types
    from pathlib import Path


def test_unhealthy_status_json_survives_exit_one(
    companion: types.ModuleType, clock: list[float], probes: _Probes
) -> None:
    """A readable unhealthy document must remain diagnosable instead of vanish."""
    data = {
        "capacity": 4,
        "held": 4,
        "healthy": False,
        "admission": {"state": "unhealthy", "ready": False},
    }
    probes.replies[STATUS] = _completed(STATUS, data, code=1)
    snapshot = companion.collect(3.0)
    assert snapshot["live"]["status"] == "ok", (
        "A readable unhealthy status is available diagnostic data"
    )
    assert snapshot["live"]["data"] == data, (
        "The unhealthy document must retain its structured fields"
    )
    assert "Unhealthy" in snapshot["assessments"]["Compile admission"], (
        "Readable data must not disguise an unhealthy supervisor as healthy"
    )
    assert "not ready" in snapshot["assessments"]["Compile admission"], (
        "Unhealthy admission must not be labelled ready"
    )


def test_status_failure_cannot_claim_a_healthy_supervisor(
    companion: types.ModuleType, clock: list[float], probes: _Probes
) -> None:
    """Contradictory successful-health data cannot override a failed status check."""
    probes.replies[STATUS] = _completed(
        STATUS, {"capacity": 4, "held": 0, "healthy": True}, code=1
    )
    live = companion.collect(3.0)["live"]
    assert live["status"] == "unavailable", (
        "Contradictory exit status and health data must be unavailable"
    )
    assert live["error"] == "status-exit-mismatch", (
        "The contradiction must retain its bounded diagnostic reason"
    )


@pytest.mark.parametrize("query", [STATUS, METRICS])
def test_invalid_byte_output_is_unavailable_without_leaking_the_decoder_error(
    companion: types.ModuleType, clock: list[float], probes: _Probes, query: str
) -> None:
    """Text decoding failures have the same bounded failure semantics as bad JSON."""
    probes.replies[query] = UnicodeDecodeError("utf-8", b"\xff", 0, 1, "private detail")
    snapshot = companion.collect(3.0)
    part = snapshot["live" if query == STATUS else "metrics"]
    assert part["status"] == "unavailable", (
        "An invalid text encoding must make that probe unavailable"
    )
    assert part["error"] == "invalid-encoding", (
        "Encoding failures must expose a fixed error token"
    )
    assert "private detail" not in json.dumps(snapshot), (
        "Decoder exception details must remain private"
    )


@pytest.mark.parametrize(
    "output", ["not json", "null", "[]", '{"healthy":true}', '{"healthy":NaN}']
)
def test_invalid_status_is_explicitly_unavailable(
    companion: types.ModuleType, clock: list[float], probes: _Probes, output: str
) -> None:
    """Malformed live responses must not become a healthy empty pool."""
    probes.replies[STATUS] = subprocess.CompletedProcess(
        [STATUS], 0, output, "private stderr"
    )
    live = companion.collect(3.0)["live"]
    assert live["status"] == "unavailable", (
        "Malformed live output cannot represent a usable supervisor observation"
    )
    assert live["data"] is None, (
        "Malformed live output must not synthesize an empty healthy pool"
    )


def test_relative_xdg_override_uses_the_home_cache(
    companion: types.ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The cache location must never depend on the dashboard's working directory."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CACHE_HOME", "relative-cache")
    assert (
        companion._cache_path()
        == tmp_path / ".cache/sysdoctor/buildlimits-metrics.json"
    ), "A relative XDG override must not make state depend on the working directory"


@pytest.mark.parametrize("timeout", [0, -1, 31, float("nan"), float("inf"), True])
def test_invalid_timeout_is_rejected_before_a_probe(
    companion: types.ModuleType, probes: _Probes, timeout: float
) -> None:
    """Every subprocess budget must be finite, positive, and bounded."""
    with pytest.raises(ValueError, match="timeout must be finite"):
        companion.collect(timeout)
    assert probes.calls == [], (
        "Invalid timeout budgets must be rejected before any command runs"
    )


def test_json_cli_uses_the_same_snapshot(
    companion: types.ModuleType,
    probes: _Probes,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """CLI JSON retains structured numeric fields and its matching assessments."""
    monkeypatch.setattr(
        sys, "argv", ["sysdoctor-buildlimits", "--json", "--timeout", "2"]
    )
    assert companion.main() == 0, "A valid JSON request must complete successfully"
    output = json.loads(capsys.readouterr().out)
    assert output["version"] == 1, (
        "CLI output must retain the version-one dashboard protocol"
    )
    assert output["live"]["data"]["capacity"] == 4, (
        "Structured live capacity must remain numeric"
    )
    assert len(output["assessments"]) == 6, (
        "The CLI snapshot must contain all six buildlimits assessments"
    )
