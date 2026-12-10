"""Keep the companion boundary from publishing unusable telemetry."""

import json
import subprocess  # ruff: ignore[suspicious-subprocess-import] - tests guard the process boundary.
import sys
import typing as typ

import pytest

import sysdoctor.buildlimits_snapshot as buildlimits_snapshot_api
import sysdoctor.cargo_snapshot as cargo_snapshot_api
import sysdoctor.command as command_api

if typ.TYPE_CHECKING:
    import collections.abc as cabc


def _snapshot() -> dict:
    """Build a valid Cargo snapshot the viewer will format."""
    return {
        "version": 1,
        "state_status": "ok",
        "locks": [
            {
                "name": ".package-cache",
                "status": "ok",
                "shared_holders": 0,
                "exclusive_holders": 1,
                "queue_depth": 3,
                "oldest_observed_wait_seconds": 12.5,
            },
            {
                "name": ".package-cache-mutate",
                "status": "missing",
                "shared_holders": 0,
                "exclusive_holders": 0,
                "queue_depth": None,
                "oldest_observed_wait_seconds": None,
            },
        ],
    }


def _cargo(monkeypatch: pytest.MonkeyPatch, payload: str) -> dict:
    """Read one scripted sampler payload through the boundary."""
    monkeypatch.setattr(command_api, "command", lambda _argv, _timeout: (0, payload))
    return cargo_snapshot_api.cargo_cache_snapshot(3)


def test_valid_snapshot_survives_the_boundary(monkeypatch: pytest.MonkeyPatch) -> None:
    """A healthy sampler payload reaches the dashboard unchanged."""
    snapshot = _snapshot()
    assert _cargo(monkeypatch, json.dumps(snapshot)) == snapshot, "valid data is kept"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda row: row.update(status=[]),
        lambda row: row.update(status="invented"),
        lambda row: row.update(exclusive_holders=True),
        lambda row: row.update(oldest_observed_wait_seconds=10**400),
        lambda row: row.update(oldest_observed_wait_seconds=float("inf")),
    ],
    ids=[
        "status-list",
        "status-unknown",
        "boolean-counter",
        "huge-age",
        "infinite-age",
    ],
)
def test_unusable_lock_rows_report_unavailable(
    monkeypatch: pytest.MonkeyPatch,
    mutate: cabc.Callable[[dict], object],
) -> None:
    """Malformed rows never reach the renderer, which cannot format them."""
    snapshot = _snapshot()
    mutate(snapshot["locks"][0])

    assert _cargo(monkeypatch, json.dumps(snapshot))["status"] == "unavailable", (
        "an unformattable row must not reach the dashboard"
    )


@pytest.mark.parametrize("field", ["status", "state_status"])
def test_non_string_status_values_report_unavailable(
    monkeypatch: pytest.MonkeyPatch,
    field: str,
) -> None:
    """The renderer compares both status values against a set."""
    snapshot = _snapshot()
    snapshot[field] = {}

    assert _cargo(monkeypatch, json.dumps(snapshot))["status"] == "unavailable", (
        "an unhashable status must be rejected at the boundary"
    )


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity", "1e999"])
def test_non_finite_constants_are_unavailable(
    monkeypatch: pytest.MonkeyPatch,
    constant: str,
) -> None:
    """A document strict JSON consumers reject is not treated as telemetry."""
    payload = json.dumps(_snapshot()).replace(
        '"queue_depth": 3', f'"queue_depth": {constant}'
    )

    assert _cargo(monkeypatch, payload)["status"] == "unavailable", (
        "a non-finite constant must not reach the JSON output"
    )


def test_buildlimits_rejects_non_finite_metrics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The buildlimits snapshot is re-serialized, so its numbers must be finite."""
    payload = json.dumps({
        "version": 1,
        "live": {"status": "ok"},
        "metrics": {"status": "ok", "age_seconds": float("nan")},
        "assessments": {"Compile admission": "ok"},
    })

    monkeypatch.setattr(command_api, "command", lambda _argv, _timeout: (0, payload))
    snapshot = buildlimits_snapshot_api.buildlimits_snapshot(3)

    assert snapshot["live"]["status"] == "unavailable", (
        "a non-finite metric must not be published as a snapshot"
    )


def test_companion_outside_the_install_directory_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A same-named script outside the package must not be executed."""

    def refuse(*_args: object, **_kwargs: object) -> object:
        """Fail the test if the boundary starts a process."""
        pytest.fail("a companion outside the installed package must not run")

    monkeypatch.setattr(subprocess, "run", refuse)

    assert command_api.run_probe(
        [sys.executable, "/usr/bin/sysdoctor-cargo-cache", "--json"], 3
    ) == (-1, "", False), (
        "only the installed package's companion modules are allowlisted"
    )
