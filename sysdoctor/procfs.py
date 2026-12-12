"""Read procfs and cgroup text for the ``sysdoctor`` dashboard.

The dashboard reads counters from files that may be absent or unreadable,
depending on the host's capabilities. Both helpers report that absence as an
empty result rather than raising, so a row can say it is unavailable.
"""

import typing as typ

if typ.TYPE_CHECKING:
    from pathlib import Path

MIN_COUNTER_FIELDS = 2


def read(path: Path) -> str:
    """Read a procfs or cgroup file, tolerating absent capabilities.

    Parameters
    ----------
    path : Path
        File to read.

    Returns
    -------
    str
        The file's text, or an empty string when it cannot be read.
    """
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def fields(content: str) -> dict[str, int]:
    """Parse integer key/value counters.

    Parameters
    ----------
    content : str
        Text whose lines carry a named integer, such as ``/proc/vmstat``.

    Returns
    -------
    dict[str, int]
        Counters keyed by name; non-integer lines are ignored.
    """
    result = {}
    for line in content.splitlines():
        parts = line.replace(":", "").split()
        if len(parts) >= MIN_COUNTER_FIELDS and parts[1].isdigit():
            result[parts[0]] = int(parts[1])
    return result
