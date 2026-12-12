"""Validate the Cargo cache sampler snapshot for the dashboard.

The sampler is a separate installed command. Its output is checked against the
version-1 contract before any lock reaches the dashboard, so malformed
telemetry becomes an explicit unavailable row.
"""

import json
import typing as typ

import sysdoctor.cargo_validation as validation_api
import sysdoctor.command as command_api
import sysdoctor.companions as companions_api

CARGO_VERSION = 1
CACHE_LOCKS = 2
CARGO_LOCK_NAMES = frozenset({".package-cache", ".package-cache-mutate"})


def cargo_cache_snapshot(timeout: float) -> dict:
    """Read bounded lock telemetry from the installed companion sampler.

    Parameters
    ----------
    timeout : float
        Maximum seconds the sampler may run.

    Returns
    -------
    dict
        Versioned snapshot, or an explicit unavailable result.
    """
    code, output = command_api.command(
        command_api.companion_command("sysdoctor.cargo_cache"), timeout
    )
    try:
        snapshot = json.loads(
            output,
            parse_constant=companions_api.reject_constant,
            parse_float=companions_api.finite_float,
        )
    except ValueError, TypeError, RecursionError:
        snapshot = None
    if code or not _valid_cargo_snapshot(snapshot):
        return {"version": CARGO_VERSION, "status": "unavailable", "locks": []}
    return typ.cast("dict", snapshot)


def _valid_cargo_snapshot(snapshot: object) -> bool:
    """Report whether a cargo sampler payload matches the version-1 contract.

    Parameters
    ----------
    snapshot : object
        Decoded companion output.

    Returns
    -------
    bool
        Whether both cache locks are present once each with valid counters.
    """
    if not isinstance(snapshot, dict):
        return False
    if type(snapshot.get("version")) is not int:
        return False
    if snapshot.get("version") != CARGO_VERSION:
        return False
    if not _valid_statuses(snapshot):
        return False
    locks = snapshot.get("locks")
    if not isinstance(locks, list) or len(locks) != CACHE_LOCKS:
        return False
    names = set(CARGO_LOCK_NAMES)
    return validation_api.valid_locks(locks, names)


def _valid_statuses(snapshot: dict) -> bool:
    """Report whether both rendered status values are text when present.

    Parameters
    ----------
    snapshot : dict
        Decoded cargo sampler output.

    Returns
    -------
    bool
        Whether the overall and wait-tracking statuses are strings or absent.
    """
    for field in ("status", "state_status"):
        value = snapshot.get(field)
        if value is not None and not isinstance(value, str):
            return False
    return True
