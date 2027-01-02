"""Read the user's service manager's journal records about Lody's OOM kills.

``kills`` runs the two fixed reads in ``command_journals`` and turns their
records into the typed events that ``lody_kills`` weighs; it alone knows their
fields and message texts. The second read runs only when that module asks for
it.
"""

import json
import math
import typing as typ

import sysdoctor.activity as activity_api
import sysdoctor.command as command_api
import sysdoctor.command_journals as journals_api
import sysdoctor.lody_kills as kills_api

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


def _journal_event(
    record: tuple[float, str, str],
) -> kills_api.JournalEvent | None:
    """Say what one of the service manager's messages reports.

    Returns
    -------
    sysdoctor.lody_kills.JournalEvent | None
        An OOM notice or a sign of a reload, or ``None`` for any other message.
    """
    stamp, message, unit = record
    if "killed by the OOM killer" in message:
        return kills_api.OomNotice(stamp, unit)
    if message.startswith("Reloading"):
        finished = message.startswith("Reloading finished")
        return kills_api.Reload(stamp, finished=finished)
    return None


def _reload_check(timeout: float, read: JournalReader) -> kills_api.ReloadVisibility:
    """Ask whether any line from the reload function exists since boot.

    Returns
    -------
    sysdoctor.lody_kills.ReloadVisibility
        Whether such a line was found, was not, or the read failed.
    """
    output = read(command_api.LODY_RELOAD_CHECK, timeout)
    if output is None:
        return kills_api.ReloadVisibility.UNKNOWN
    if any(_journal_record(line) for line in output.splitlines()):
        return kills_api.ReloadVisibility.SHOWN
    return kills_api.ReloadVisibility.ABSENT


def _translate(output: str) -> kills_api.NoticeHistory:
    """Turn the first read's records into what they hold.

    Returns
    -------
    sysdoctor.lody_kills.NoticeHistory
        The unit's notices, the reloads, and where a full read was cut.
    """
    lines = output.splitlines()
    records = [record for line in lines if (record := _journal_record(line))]
    # Every other record comes from the function that logs reloads, which is
    # matched by an internal name.
    is_full = len(lines) >= journals_api.LODY_OOM_RECORDS
    oldest = min((stamp for stamp, _, _ in records), default=-math.inf)
    events = [event for record in records if (event := _journal_event(record))]
    return kills_api.classify(events, command_api.UNITS[0], oldest if is_full else None)


def kills(
    timeout: float, read: JournalReader = activity_api.journal_output
) -> tuple[list[float], kills_api.JournalGap]:
    """Read when the service manager noted OOM kills in the unit.

    Returns
    -------
    tuple[list[float], sysdoctor.lody_kills.JournalGap]
        Kill times and the journal's gap, as ``weigh_journal`` decides them.
    """
    output = read(command_api.LODY_OOM_JOURNAL, timeout)
    if output is None:
        return kills_api.weigh_journal(None)
    found = _translate(output)
    check = (
        _reload_check(timeout, read) if kills_api.needs_reload_check(found) else None
    )
    return kills_api.weigh_journal(found, check)
