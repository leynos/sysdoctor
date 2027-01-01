"""Read the OOM kills that the user's service manager journalled for Lody.

``kills`` returns their times and says why the evidence is not whole when the
journal could not be read, was cut short, or cannot be cleared of reload
echoes. It runs only the two fixed reads in ``command_journals``.
"""

import json
import math
import typing as typ

import sysdoctor.activity as activity_api
import sysdoctor.command as command_api
import sysdoctor.command_journals as journals_api
import sysdoctor.lody_restarts as restarts_api

if typ.TYPE_CHECKING:
    import collections.abc as cabc


# Runs one journal command within a timeout; ``None`` when it failed.
type JournalReader = cabc.Callable[[list[str], float], str | None]


def _journal_record(line: str) -> tuple[float, str, str] | None:
    """Read one JSON journal record's time, message and unit.

    Returns
    -------
    tuple[float, str, str] | None
        Epoch seconds, message and unit, or ``None`` for an unusable record.
    """
    try:
        record = json.loads(line)
        stamp = int(record["__REALTIME_TIMESTAMP"]) / 1e6
        message = record["MESSAGE"]
        unit = record.get("USER_UNIT", "")
    except ValueError, KeyError, TypeError:
        return None
    return (stamp, message, unit) if isinstance(message, str) else None


def _reload_doubt(timeout: float, read: JournalReader) -> str:
    """Ask whether any line from the reload function exists since boot.

    Returns
    -------
    str
        ``""`` when one does, so a day without reload lines was only a day
        without reloads; otherwise why that cannot be told.
    """
    output = read(command_api.LODY_RELOAD_CHECK, timeout)
    if output is None:
        return "cannot tell: reload check failed"
    if any(_journal_record(line) for line in output.splitlines()):
        return ""
    return "cannot tell: no reload record"


def kills(
    timeout: float, read: JournalReader = activity_api.journal_output
) -> tuple[list[float], str]:
    """Read when the service manager noted OOM kills in the unit.

    Returns
    -------
    tuple[list[float], str]
        Kill times, and the journal's gap: ``""``, ``unavailable`` when the
        probe failed, ``cannot tell: ...`` when notices repeat and nothing
        shows that reload lines can be read, or ``incomplete`` when
        it returned as many records as it may, so older ones may be missing.
    """
    output = read(command_api.LODY_OOM_JOURNAL, timeout)
    if output is None:
        return [], "unavailable"
    lines = output.splitlines()
    records = [record for line in lines if (record := _journal_record(line))]
    is_full = len(lines) >= journals_api.LODY_OOM_RECORDS
    notices = [
        stamp
        for stamp, message, unit in records
        if unit == command_api.UNITS[0] and "killed by the OOM killer" in message
    ]
    # Every other record comes from the function that logs reloads, which is
    # matched by an internal name. With none, repeated notices may be repeats.
    is_blind = not any(message.startswith("Reloading") for _, message, _ in records)
    doubt = _reload_doubt(timeout, read) if is_blind and len(notices) > 1 else ""
    if doubt:
        return [], doubt
    finished = [
        stamp
        for stamp, message, _ in records
        if message.startswith("Reloading finished")
    ]
    oldest = min((stamp for stamp, _, _ in records), default=-math.inf)
    genuine = restarts_api.genuine_kills(
        notices, finished, oldest if is_full else -math.inf
    )
    return genuine, "incomplete" if is_full else ""
