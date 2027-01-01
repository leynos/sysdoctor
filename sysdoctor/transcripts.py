"""Read native agent lifecycle evidence for the ``sysdoctor`` dashboard.

The module scans a runtime transcript backwards within a byte budget and
classifies the newest record that carries lifecycle information. Records it
cannot decode, and records without lifecycle evidence, are skipped rather than
treated as state.

It imports ``turns`` for the state rules. ``claude`` calls ``observed_turn``;
``agents`` calls ``observed_turn`` and ``codex_role`` for Codex workers.
"""

import datetime as dt
import json
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

import sysdoctor.turns as turn_api

CODEX_STATE_MARKERS = (b'"task_started"', b'"task_complete"', b'"turn_aborted"')
CLAUDE_FINISHED_STOP_REASONS = frozenset({"end_turn", "stop_sequence"})
CODEX_EVENT_STATES = {
    "task_started": "unfinished",
    "task_complete": "finished",
    "turn_aborted": "ended_early",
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


def _codex_state(record: dict) -> str | None:
    """Classify a Codex event record by its event type.

    Returns
    -------
    str | None
        Lifecycle evidence, or no lifecycle information in this record.
    """
    payload = record.get("payload")
    if record.get("type") != "event_msg" or not isinstance(payload, dict):
        return None
    event = payload.get("type")
    return CODEX_EVENT_STATES.get(event) if isinstance(event, str) else None


def _claude_state(record: dict) -> str | None:
    """Classify a Claude reply or user record by its stop metadata.

    Returns
    -------
    str | None
        Lifecycle evidence, or no lifecycle information in this record.
    """
    message = record.get("message")
    if record.get("type") not in {"assistant", "user"} or not isinstance(message, dict):
        return None
    stop_reason = message.get("stop_reason")
    if stop_reason is not None and not isinstance(stop_reason, str):
        return None
    if record.get("type") == "assistant" and record.get("isApiErrorMessage") is True:
        return "ended_early"
    if stop_reason in CLAUDE_FINISHED_STOP_REASONS:
        return "finished"
    return "ended_early" if stop_reason == "max_tokens" else "unfinished"


def _native_state(record: dict, kind: str) -> str | None:
    """Classify a lifecycle record without interpreting conversation text.

    Only metadata is read: Claude's ``stop_reason`` and ``isApiErrorMessage``
    fields, and Codex event types. An API error is recorded as a synthetic
    ``stop_sequence`` reply, and ``max_tokens`` means the reply was cut off,
    so neither is a normal finish.

    Returns
    -------
    str | None
        ``unfinished``, ``finished`` or ``ended_early`` evidence, or no
        lifecycle information in this record.
    """
    return _codex_state(record) if kind == "codex" else _claude_state(record)


def native_record(path: Path, kind: str) -> tuple[str, float | None]:
    """Read the latest lifecycle evidence backwards, with a per-file byte cap.

    Returns
    -------
    tuple[str, float | None]
        Lifecycle evidence and its time in epoch seconds; unavailable evidence
        remains unknown.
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
    return "unknown", None


def quiet_for(path: Path, now: float) -> float | None:
    """Measure how long a transcript has gone without a write.

    Returns
    -------
    float | None
        Seconds since the last modification, or no evidence.
    """
    try:
        return max(0.0, now - path.stat().st_mtime)
    except OSError:
        return None


def observed_turn(
    path: Path, kind: str, role: str, now: float
) -> tuple[str, tuple[str, float | None]]:
    """Read one transcript and classify its turn at ``now``.

    Returns
    -------
    tuple[str, tuple[str, float | None]]
        The inventory state, and the lifecycle evidence with its record time.
    """
    record = native_record(path, kind)
    return turn_api.turn_state(record[0], quiet_for(path, now), role), record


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


def _record_evidence(record: dict, kind: str) -> tuple[str, float | None] | None:
    """Return a record's lifecycle state and stamp when it carries one.

    Parameters
    ----------
    record : dict
        One decoded transcript record.
    kind : str
        Native runtime the record belongs to.

    Returns
    -------
    tuple[str, float | None] | None
        Lifecycle state and record time, or ``None`` when the record has none.
    """
    state = _native_state(record, kind)
    if not state:
        return None
    return state, _epoch(record.get("timestamp"))


def _epoch(stamp: object) -> float | None:
    """Read a record's ISO 8601 stamp as an instant that can be ordered.

    A stamp without an offset names no instant, so it is treated as missing.

    Returns
    -------
    float | None
        Epoch seconds, or ``None`` when the stamp cannot be read.
    """
    if not isinstance(stamp, str):
        return None
    try:
        moment = dt.datetime.fromisoformat(stamp)
    except ValueError:
        return None
    return None if moment.tzinfo is None else moment.timestamp()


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
