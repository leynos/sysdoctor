"""Decide which OOM notices stand for kills, and what the journal cannot show.

``lody_journal`` turns the service manager's records into ``JournalEvent``
values, and ``classify`` says which of them count for a unit. This module is
pure: it reads nothing, knows no journal field or message, and words nothing
for the dashboard.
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


class ReloadVisibility(enum.Enum):
    """Whether any reload since boot can be seen in the journal."""

    SHOWN = enum.auto()
    ABSENT = enum.auto()
    UNKNOWN = enum.auto()


@dataclasses.dataclass(frozen=True, slots=True)
class NoticeHistory:
    """The unit's OOM notices and the reloads around them, in epoch seconds.

    ``reloads`` are the times reloads finished. ``shows_reloads`` is set by any
    sign of a reload, which shows that reloads can be seen at all.
    ``complete_from`` is where the history begins when older records may have
    been left out, and otherwise ``None``.
    """

    notices: cabc.Sequence[float] = ()
    reloads: cabc.Sequence[float] = ()
    shows_reloads: bool = False
    complete_from: float | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class OomNotice:
    """The service manager's note that the OOM killer struck in a unit."""

    at: float
    unit: str


@dataclasses.dataclass(frozen=True, slots=True)
class Reload:
    """A sign of a daemon-reload, and whether it reports that one finished."""

    at: float
    finished: bool


type JournalEvent = OomNotice | Reload


def classify(
    events: cabc.Sequence[JournalEvent],
    unit: str,
    complete_from: float | None = None,
) -> NoticeHistory:
    """Sort the journal's events into a unit's OOM notices and the reloads.

    Parameters
    ----------
    events : collections.abc.Sequence[JournalEvent]
        What the journal read returned.
    unit : str
        The unit whose OOM notices count.
    complete_from : float | None
        Where the history begins when older records may have been left out.

    Returns
    -------
    NoticeHistory
        The unit's notices, the reloads that finished, and whether any event
        shows a reload.

    Examples
    --------
    >>> classify([Reload(5.0, finished=True)], "a.service").reloads
    [5.0]
    """
    reloads = [event for event in events if isinstance(event, Reload)]
    return NoticeHistory(
        notices=[
            event.at
            for event in events
            if isinstance(event, OomNotice) and event.unit == unit
        ],
        reloads=[reload.at for reload in reloads if reload.finished],
        shows_reloads=bool(reloads),
        complete_from=complete_from,
    )


def needs_reload_check(history: NoticeHistory) -> bool:
    """Report whether the notices could be repeats that nothing here can show.

    Parameters
    ----------
    history : NoticeHistory
        The notices and the reloads around them.

    Returns
    -------
    bool
        Whether notices repeat and no reload is shown.

    Examples
    --------
    >>> needs_reload_check(NoticeHistory(notices=(1.0, 2.0)))
    True
    """
    return not history.shows_reloads and len(history.notices) > 1


def weigh_journal(
    history: NoticeHistory | None, reloads_seen: ReloadVisibility | None = None
) -> tuple[list[float], JournalGap]:
    """Decide which notices stand for kills, and what the journal cannot show.

    A notice within ``RELOAD_ECHO_SECONDS`` after a reload is taken for its
    repeat, so a real kill in that second goes unreported, and no gap says so:
    every reload repeats the notices, and each would leave the count in doubt.

    Parameters
    ----------
    history : NoticeHistory | None
        The notices and reloads, or ``None`` when they could not be read.
    reloads_seen : ReloadVisibility | None
        Whether any reload can be seen, needed only if ``needs_reload_check``.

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
    if history is None:
        return [], JournalGap.UNAVAILABLE
    if needs_reload_check(history) and reloads_seen is not ReloadVisibility.SHOWN:
        if reloads_seen is ReloadVisibility.ABSENT:
            return [], JournalGap.NO_RELOAD_RECORD
        return [], JournalGap.CHECK_FAILED
    notices, reloads = history.notices, history.reloads
    if history.complete_from is None:
        return notices_no_reload_explains(notices, reloads), JournalGap.NONE
    kills = notices_no_reload_explains(notices, reloads, history.complete_from)
    return kills, JournalGap.INCOMPLETE


def notices_no_reload_explains(
    notices: cabc.Sequence[float],
    reloads: cabc.Sequence[float],
    known_from: float = -math.inf,
) -> list[float]:
    """Keep the OOM notices that no daemon-reload explains.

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
        The times of the notices that no reload explains.

    Examples
    --------
    >>> notices_no_reload_explains([100.05, 300.0], reloads=[100.0])
    [300.0]
    """
    return [
        notice
        for notice in notices
        if notice - known_from > RELOAD_ECHO_SECONDS
        and not any(0 <= notice - done <= RELOAD_ECHO_SECONDS for done in reloads)
    ]
