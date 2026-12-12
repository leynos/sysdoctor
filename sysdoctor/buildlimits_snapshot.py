"""Validate the buildlimits companion snapshot for the dashboard.

The companion is a separate installed command. Its output is checked against
the version-1 contract before any assessment reaches the dashboard, so
malformed or oversized telemetry becomes an explicit unavailable row.
"""

import json
import typing as typ
from itertools import starmap

import sysdoctor.command as command_api
import sysdoctor.companions as companions_api

BUILDLIMITS_VERSION = 1
MAX_ASSESSMENTS = 8
MAX_ASSESSMENT_KEY = 80
MAX_ASSESSMENT_VALUE = 4096
REQUIRED_ASSESSMENT = "Compile admission"


def buildlimits_snapshot(timeout: float) -> dict:
    """Read bounded live status and cached history from the companion.

    Parameters
    ----------
    timeout : float
        Per-probe budget; allow both sequential probes plus process overhead.

    Returns
    -------
    dict
        Versioned telemetry and its assessments, or explicit unavailable data.

    Examples
    --------
    If the companion is missing, ``buildlimits_snapshot(3)["live"]["status"]``
    is ``"unavailable"`` rather than implying that the compiler queue is empty.
    """
    code, output = command_api.command(
        command_api.companion_command(
            "sysdoctor.buildlimits_cli", "--timeout", str(timeout)
        ),
        2 * timeout + 1,
    )
    try:
        snapshot = json.loads(
            output,
            parse_constant=companions_api.reject_constant,
            parse_float=companions_api.finite_float,
        )
    except ValueError, TypeError, RecursionError:
        return _unavailable_buildlimits()
    if code or not _valid_buildlimits(snapshot):
        return _unavailable_buildlimits()
    return typ.cast("dict", snapshot)


def _unavailable_buildlimits() -> dict:
    """Build the explicit unavailable snapshot for the buildlimits companion.

    Returns
    -------
    dict
        Versioned envelope whose live, metrics and assessment sections all
        report unavailability.
    """
    return {
        "version": BUILDLIMITS_VERSION,
        "live": {
            "status": "unavailable",
            "exit_code": -1,
            "data": None,
            "error": "companion-failed",
        },
        "metrics": {
            "status": "unavailable",
            "collected_at": None,
            "age_seconds": None,
            "error": "companion-failed",
            "report": None,
        },
        "assessments": {"Compile admission": "Unavailable: buildlimits companion"},
    }


def _valid_buildlimits(snapshot: object) -> bool:
    """Report whether a companion payload matches the version-1 contract.

    Parameters
    ----------
    snapshot : object
        Decoded companion output.

    Returns
    -------
    bool
        Whether the envelope, its sections and its assessments are usable.
    """
    if not isinstance(snapshot, dict):
        return False
    if not _has_version(snapshot, BUILDLIMITS_VERSION):
        return False
    if not all(isinstance(snapshot.get(key), dict) for key in ("live", "metrics")):
        return False
    return _valid_assessments(snapshot.get("assessments"))


def _has_version(snapshot: dict, version: int) -> bool:
    """Report whether a snapshot declares the expected integer version.

    Parameters
    ----------
    snapshot : dict
        Decoded companion output.
    version : int
        Version the contract expects.

    Returns
    -------
    bool
        Whether the declared version is an integer equal to the expectation.
    """
    if type(snapshot.get("version")) is not int:
        return False
    return snapshot["version"] == version


def _valid_assessments(assessments: object) -> bool:
    """Report whether the assessment mapping is bounded and complete.

    Parameters
    ----------
    assessments : object
        Decoded assessment section.

    Returns
    -------
    bool
        Whether every row is bounded text and the required row is present.
    """
    if not isinstance(assessments, dict):
        return False
    if not 1 <= len(assessments) <= MAX_ASSESSMENTS:
        return False
    if REQUIRED_ASSESSMENT not in assessments:
        return False
    return all(starmap(_valid_assessment_row, assessments.items()))


def _valid_assessment_row(key: object, value: object) -> bool:
    """Report whether one assessment row carries bounded text.

    Parameters
    ----------
    key : object
        Assessment area name.
    value : object
        Rendered assessment text.

    Returns
    -------
    bool
        Whether both fields are non-empty bounded strings.
    """
    key_ok = isinstance(key, str) and 0 < len(key) <= MAX_ASSESSMENT_KEY
    value_ok = isinstance(value, str) and 0 < len(value) <= MAX_ASSESSMENT_VALUE
    return key_ok and value_ok
