"""Read the timestamp that leads a Lody log line.

It is pure: it imports nothing from ``sysdoctor`` and reads nothing.
"""

import datetime as dt


def line_timestamp(line: str) -> float | None:
    """Read a log line's leading timestamp as epoch seconds.

    Parameters
    ----------
    line : str
        One log line.

    Returns
    -------
    float | None
        The parsed timestamp, or ``None`` when the line has none.

    Examples
    --------
    >>> line_timestamp("1970-01-01T00:00:01.000Z [INFO] [agent] done")
    1.0
    >>> line_timestamp("a line without one") is None
    True
    """
    try:
        return dt.datetime.fromisoformat(line[:24]).timestamp()
    except ValueError:
        return None
