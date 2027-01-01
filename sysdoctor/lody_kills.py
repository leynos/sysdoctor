"""Decide which OOM notices stand for kills, and what the journal cannot show.

``lody_journal`` reads the service manager's records into a ``JournalRead``.
This module is pure: it reads nothing, and words nothing for the dashboard.
"""

import dataclasses
import enum
import math
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc

# The service manager repeats a unit's OOM notice as it finishes a reload.
RELOAD_ECHO_SECONDS = 1.0


class JournalGap(enum.Enum):
    """Why the journal's evidence of kills is not whole, if it is not."""

    NONE = enum.auto()
    UNAVAILABLE = enum.auto()
    INCOMPLETE = enum.auto()
    CHECK_FAILED = enum.auto()
    NO_RELOAD_RECORD = enum.auto()


class ReloadCheck(enum.Enum):
    """What the second read, for any reload record in this boot, found."""

    FOUND = enum.auto()
    NOT_FOUND = enum.auto()
    FAILED = enum.auto()


@dataclasses.dataclass(frozen=True, slots=True)
class JournalRead:
    """What one read of the journal held, in epoch seconds.

    ``notices`` are the unit's OOM notices and ``reloads`` the times reloads
    finished. ``has_reload_record`` is set by any record of a reload, which
    shows that reload lines can be read at all. ``cut_before`` is the oldest
    record read when the read returned as many as it may, and otherwise
    ``None``.
    """

    notices: cabc.Sequence[float] = ()
    reloads: cabc.Sequence[float] = ()
    has_reload_record: bool = False
    cut_before: float | None = None


def needs_reload_check(read: JournalRead) -> bool:
    """Report whether the notices could be repeats that nothing here can show.

    Parameters
    ----------
    read : JournalRead
        What the first read held.

    Returns
    -------
    bool
        Whether notices repeat and no reload record was read.

    Examples
    --------
    >>> needs_reload_check(JournalRead(notices=(1.0, 2.0)))
    True
    """
    return not read.has_reload_record and len(read.notices) > 1


def weigh_journal(
    read: JournalRead | None, check: ReloadCheck | None = None
) -> tuple[list[float], JournalGap]:
    """Decide which notices stand for kills, and what the journal cannot show.

    Parameters
    ----------
    read : JournalRead | None
        What the first read held, or ``None`` when it failed.
    check : ReloadCheck | None
        The second read's outcome, needed only if ``needs_reload_check``.

    Returns
    -------
    tuple[list[float], JournalGap]
        The kill times, and the gap. Repeated notices that cannot be cleared
        name no kill.

    Examples
    --------
    >>> weigh_journal(None)[1].name
    'UNAVAILABLE'
    """
    if read is None:
        return [], JournalGap.UNAVAILABLE
    if needs_reload_check(read) and check is not ReloadCheck.FOUND:
        if check is ReloadCheck.NOT_FOUND:
            return [], JournalGap.NO_RELOAD_RECORD
        return [], JournalGap.CHECK_FAILED
    if read.cut_before is None:
        return genuine_kills(read.notices, read.reloads), JournalGap.NONE
    kills = genuine_kills(read.notices, read.reloads, read.cut_before)
    return kills, JournalGap.INCOMPLETE


def genuine_kills(
    notices: cabc.Sequence[float],
    reloads: cabc.Sequence[float],
    known_from: float = -math.inf,
) -> list[float]:
    """Drop the OOM notices that a daemon-reload repeated.

    The service manager writes a unit's notice again as each reload finishes,
    so one that follows within ``RELOAD_ECHO_SECONDS`` is not a kill. A real
    kill in that second is lost with it.

    Parameters
    ----------
    notices : collections.abc.Sequence[float]
        Times of the unit's OOM notices, in epoch seconds.
    reloads : collections.abc.Sequence[float]
        Times at which reloads finished.
    known_from : float
        Time of the oldest record read when older ones were cut off. A notice
        this close after it may follow a reload that was not read.

    Returns
    -------
    list[float]
        The times of the notices that stand for kills.

    Examples
    --------
    >>> genuine_kills([100.05, 300.0], reloads=[100.0])
    [300.0]
    """
    return [
        notice
        for notice in notices
        if notice - known_from > RELOAD_ECHO_SECONDS
        and not any(0 <= notice - done <= RELOAD_ECHO_SECONDS for done in reloads)
    ]
