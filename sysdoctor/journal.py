"""Read one record of a ``journalctl -o json`` export.

``entry`` gives the record's time, message and other fields, so that every
reader of the journal dates and rejects records the same way. A
``JournalReader`` is what those readers take to run their command, so that a
caller can supply another.
"""

import json
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc

# Runs one journal command within a timeout; ``None`` when it failed.
type JournalReader = cabc.Callable[[list[str], float], str | None]


def entry(line: str) -> tuple[float, str, dict[str, object]] | None:
    """Read one JSON journal record.

    Parameters
    ----------
    line : str
        One line of the export.

    Returns
    -------
    tuple[float, str, dict[str, object]] | None
        Epoch seconds, the message and all fields, or ``None`` for a record
        without a usable time or text message.

    Examples
    --------
    >>> entry('{"__REALTIME_TIMESTAMP": "2000000", "MESSAGE": "done"}')[:2]
    (2.0, 'done')
    >>> entry("not json") is None
    True
    """
    try:
        fields = json.loads(line)
        stamp = int(fields["__REALTIME_TIMESTAMP"]) / 1e6
        message = fields["MESSAGE"]
    except ValueError, KeyError, TypeError:
        return None
    return (stamp, message, fields) if isinstance(message, str) else None
