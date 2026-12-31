"""Own sysdoctor's fixed read-only buildlimits probes and JSON validation."""

import json
import subprocess  # ruff: ignore[suspicious-subprocess-import] - bounded fixed read-only probes.
import typing as typ

WINDOW_SECONDS = 900
MAX_RECORDS = 10000
MAX_PROBE_BYTES = 16 * 1024 * 1024
STATUS_COMMAND = ("build-limits-status", "--json")
METRICS_COMMAND = (
    "build-limits-metrics",
    "--since",
    "15m",
    "--max-records",
    str(MAX_RECORDS),
    "--json",
)
ALLOWED_COMMANDS = frozenset({STATUS_COMMAND, METRICS_COMMAND})
# Lifecycle states of a held compiler group, keyed to their admission counter.
GROUP_COUNTERS = {
    "running": "running",
    "draining": "draining",
    "server-drain": "server_drain",
}


def decode_document(text: str) -> dict[str, object] | None:
    """Decode one finite JSON object without accepting partial or malformed data.

    Parameters
    ----------
    text : str
        Complete command output or a bounded cache document.

    Returns
    -------
    dict[str, object] | None
        The decoded object, or ``None`` when it cannot be safely interpreted.

    Examples
    --------
    >>> decode_document("[]") is None
    True
    """
    try:
        document: object = json.loads(text)
        json.dumps(document, allow_nan=False)
    except ValueError, TypeError, RecursionError:
        return None
    if not isinstance(document, dict):
        return None
    return {key: value for key, value in document.items() if isinstance(key, str)}


def probe(
    argv: tuple[str, ...], timeout: float
) -> tuple[int, dict[str, object] | None, str | None]:
    """Run an allowlisted probe without exposing stderr or raw error details.

    Parameters
    ----------
    argv : tuple[str, ...]
        Exactly ``STATUS_COMMAND`` or ``METRICS_COMMAND``; CLI arguments cannot
        choose a different command or change the journal query bounds.
    timeout : float
        Positive, bounded per-command budget validated by the companion.

    Returns
    -------
    tuple[int, dict[str, object] | None, str | None]
        Exit status, decoded document, and a fixed error token if unavailable.

    Examples
    --------
    An unrecognized command is rejected before process creation:

    >>> probe(("unsupported",), 3.0)
    (-1, None, 'unsupported-probe')
    """
    if argv not in ALLOWED_COMMANDS:
        return -1, None, "unsupported-probe"
    try:
        result = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] - fixed allowlist only.
            argv, capture_output=True, text=True, timeout=timeout, check=False
        )
    except subprocess.TimeoutExpired:
        return -1, None, "timeout"
    except OSError:
        return -1, None, "command-unavailable"
    except UnicodeError:
        return -1, None, "invalid-encoding"
    if len(result.stdout) > MAX_PROBE_BYTES:
        return result.returncode, None, "oversized-response"
    document = decode_document(result.stdout)
    return result.returncode, document, None if document is not None else "invalid-json"


def is_counter(value: object) -> typ.TypeGuard[int]:
    """Recognize non-negative integer counters without accepting boolean flags.

    Parameters
    ----------
    value : object
        A counter decoded from JSON.

    Returns
    -------
    bool
        Whether the observation is an integer counter rather than a flag.

    Examples
    --------
    >>> is_counter(False)
    False
    >>> is_counter(0)
    True
    """
    if isinstance(value, bool):
        return False
    return isinstance(value, int) and value >= 0


def _valid_live(data: dict[str, object] | None) -> bool:
    """Check the established health and slot fields, allowing older supervisors.

    Returns
    -------
    bool
        Whether health and non-negative slot counts have valid types.
    """
    if data is None or not isinstance(data.get("healthy"), bool):
        return False
    capacity = data.get("capacity")
    if not is_counter(capacity) or capacity == 0:
        return False
    return is_counter(data.get("held"))


def live_status(timeout: float) -> dict[str, object]:
    """Preserve readable unhealthy status instead of hiding its diagnostics.

    Parameters
    ----------
    timeout : float
        Positive, bounded per-command budget validated by the companion.

    Returns
    -------
    dict[str, object]
        The version-one live envelope; failed probes are explicitly unavailable.

    Examples
    --------
    ``live_status(3.0)["status"]`` is ``"ok"`` for readable unhealthy exit-one
    documents, while their ``data.healthy`` remains ``False``.
    """
    code, data, error = probe(STATUS_COMMAND, timeout)
    healthy = data.get("healthy") if data is not None else None
    if code not in {0, 1}:
        error = error or "status-query-failed"
    elif not _valid_live(data):
        error = error or "invalid-status"
    elif code == 1 and healthy is True:
        error = "status-exit-mismatch"
    return {
        "status": "ok" if error is None else "unavailable",
        "exit_code": code,
        "data": data if error is None else None,
        "error": error,
    }


def _records(value: object) -> list[dict] | None:
    """Accept a list only when every entry is a record that can be counted.

    Returns
    -------
    list[dict] | None
        The entries, or ``None`` when the value cannot be counted.
    """
    if not isinstance(value, list):
        return None
    records = [entry for entry in value if isinstance(entry, dict)]
    return records if len(records) == len(value) else None


def _group_counts(groups: object, held: object) -> dict[str, int]:
    """Count held groups by state, or nothing if the list cannot be trusted.

    The producer holds one token per group and reads both in one step, so a
    list whose length differs from ``held`` is not a measurement.

    Returns
    -------
    dict[str, int]
        One count per admission counter, or an empty mapping.
    """
    records = _records(groups)
    states = [] if records is None else [record.get("state") for record in records]
    known = all(isinstance(state, str) and state in GROUP_COUNTERS for state in states)
    if records is None or len(records) != held:
        return {}
    if not known:
        return {}
    return {counter: states.count(state) for state, counter in GROUP_COUNTERS.items()}


def admission_section(data: dict[str, object]) -> object:
    """Find the admission facts in either status shape that supervisors emit.

    Supervisors with the readiness contract report an ``admission`` object,
    which is returned untouched. Older ones list only the held ``groups`` and
    the ``queued`` requests, so their counts are tallied from those lists.

    Parameters
    ----------
    data : dict[str, object]
        One decoded status document.

    Returns
    -------
    object
        The producer's ``admission`` value, or the counts that the lists
        support. It never carries a readiness verdict for an older document.

    Examples
    --------
    >>> data = {"held": 1, "groups": [{"state": "running"}], "queued": []}
    >>> admission_section(data)
    {'running': 1, 'draining': 0, 'server_drain': 0, 'queued': 0}
    """
    if "admission" in data:
        return data["admission"]
    waiting = _records(data.get("queued"))
    if waiting is not None and not all(
        is_counter(record.get("request")) for record in waiting
    ):
        waiting = None
    counts: dict[str, object] = dict(
        _group_counts(data.get("groups"), data.get("held"))
    )
    if waiting is not None:
        counts["queued"] = len(waiting)
    return counts


def valid_report(value: object) -> bool:
    """Require the fixed query window, record cap, and truncation metadata.

    Parameters
    ----------
    value : object
        Candidate summary after its raw ``history`` field has been removed.

    Returns
    -------
    bool
        Whether the summary belongs to the bounded fifteen-minute query.

    Examples
    --------
    >>> valid_report({"window_seconds": 900, "records": 0, "truncated": False})
    True
    """
    if not isinstance(value, dict):
        return False
    window = value.get("window_seconds")
    if not is_counter(window) or window != WINDOW_SECONDS:
        return False
    if "history" in value or not isinstance(value.get("truncated"), bool):
        return False
    records = value.get("records")
    return is_counter(records) and records <= MAX_RECORDS
