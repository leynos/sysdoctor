"""Read native agent lifecycle evidence for the ``sysdoctor`` dashboard.

The module scans a runtime transcript backwards within a byte budget and
classifies the newest record that carries lifecycle information. Records it
cannot decode, and records without lifecycle evidence, are skipped rather than
treated as state.
"""

import json
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

CODEX_STATE_MARKERS = (b'"task_started"', b'"task_complete"', b'"turn_aborted"')
CLAUDE_IDLE_STOP_REASONS = frozenset({"end_turn", "stop_sequence", "max_tokens"})
CODEX_EVENT_STATES = {
    "task_started": "active",
    "task_complete": "idle",
    "turn_aborted": "idle",
}


def _native_lines(path: Path) -> cabc.Iterator[bytes]:
    """Yield complete recent lines in reverse within a fixed read budget.

    Yields
    ------
    bytes
        Native records; incomplete/unreadable records provide no evidence.
    """
    try:
        with path.open("rb") as stream:
            stream.seek(0, 2)
            position = stream.tell()
            budget = 32 * 1024**2
            remainder = b""
            while position and budget:
                length = min(position, budget, 65536)
                position -= length
                budget -= length
                stream.seek(position)
                lines = (stream.read(length) + remainder).split(b"\n")
                remainder = lines.pop(0) if position else b""
                yield from reversed(lines)
    except OSError:
        pass


def _native_state(record: dict, kind: str) -> str | None:
    """Classify a lifecycle record without interpreting conversation text.

    Returns
    -------
    str | None
        Active/idle evidence, or no lifecycle information in this record.
    """
    if kind == "codex":
        payload = record.get("payload")
        if record.get("type") != "event_msg" or not isinstance(payload, dict):
            return None
        event = payload.get("type")
        return CODEX_EVENT_STATES.get(event) if isinstance(event, str) else None
    message = record.get("message")
    if record.get("type") not in {"assistant", "user"} or not isinstance(message, dict):
        return None
    stop_reason = message.get("stop_reason")
    if stop_reason is not None and not isinstance(stop_reason, str):
        return None
    return "idle" if stop_reason in CLAUDE_IDLE_STOP_REASONS else "active"


def native_record(path: Path, kind: str) -> tuple[str, str]:
    """Read the latest lifecycle evidence backwards, with a per-file byte cap.

    Returns
    -------
    tuple[str, str]
        Lifecycle state and timestamp; unavailable evidence remains unknown.
    """
    for line in _native_lines(path):
        if not _may_carry_state(line, kind):
            continue
        record = _decoded_record(line)
        if record is None:
            continue
        evidence = _record_evidence(record, kind)
        if evidence is not None:
            return evidence
    return "unknown", ""


def _may_carry_state(line: bytes, kind: str) -> bool:
    """Report whether a line can contain lifecycle evidence.

    Parameters
    ----------
    line : bytes
        One transcript record.
    kind : str
        Native runtime the record belongs to.

    Returns
    -------
    bool
        Whether the line is worth decoding for this runtime.
    """
    if kind != "codex":
        return True
    return any(token in line for token in CODEX_STATE_MARKERS)


def _decoded_record(line: bytes) -> dict | None:
    """Decode one transcript line, ignoring malformed or non-object records.

    Parameters
    ----------
    line : bytes
        One transcript record.

    Returns
    -------
    dict | None
        The decoded object, or ``None`` when the line is unusable.
    """
    try:
        record = json.loads(line)
    except ValueError, UnicodeError:
        return None
    return record if isinstance(record, dict) else None


def _record_evidence(record: dict, kind: str) -> tuple[str, str] | None:
    """Return a record's lifecycle state and stamp when it carries one.

    Parameters
    ----------
    record : dict
        One decoded transcript record.
    kind : str
        Native runtime the record belongs to.

    Returns
    -------
    tuple[str, str] | None
        Lifecycle state and timestamp, or ``None`` when the record has none.
    """
    state = _native_state(record, kind)
    if not state:
        return None
    stamp = record.get("timestamp", "")
    return state, stamp if isinstance(stamp, str) else ""


def codex_role(path: Path) -> str:
    """Read native metadata to identify in-process child threads.

    Returns
    -------
    str
        The native top-level or child role.
    """
    try:
        with path.open("rb") as stream:
            record = json.loads(stream.readline(1024**2))
        source = record["payload"]["source"]
        return "sub" if isinstance(source, dict) and "subagent" in source else "top"
    except OSError, ValueError, KeyError, TypeError:
        return "top"
