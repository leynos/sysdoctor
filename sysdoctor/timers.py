"""Decide which sweep summary tells how the sweep's last run went.

The stale-scratch sweep ends each run with one summary, which also says whether
it was a dry run. A summary is that run's only when it carries the service's
invocation identifier. Times cannot tell: a start is given in whole seconds,
and the journal may have lost the run's line and kept an earlier one from the
same second. It is pure: ``timer_journal`` reads the summaries and
``timer_report`` words the answer.
"""

import dataclasses
import enum
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc


@dataclasses.dataclass(frozen=True, slots=True)
class SweepRun:
    """What one sweep run removed, or would have removed."""

    is_dry: bool
    directories: int
    size_bytes: int


@dataclasses.dataclass(frozen=True, slots=True)
class Summary:
    """One run's summary, with the identifier of the run that wrote it."""

    invocation: str | None
    run: SweepRun


class Unknown(enum.Enum):
    """Why the last run's summary cannot be named."""

    NO_IDENTITY = enum.auto()
    NO_JOURNAL = enum.auto()
    NO_SUMMARY = enum.auto()


def last_run(
    invocation: str,
    read_summaries: cabc.Callable[[], cabc.Sequence[Summary] | None],
) -> SweepRun | Unknown:
    """Find the summary that the sweep's last invocation wrote.

    Parameters
    ----------
    invocation : str
        The identifier of the service's last run, empty when unreadable.
    read_summaries : collections.abc.Callable
        Gives the journal's summaries, oldest first, or ``None`` when it could
        not be read. It is not called without an identifier to match.

    Returns
    -------
    SweepRun | Unknown
        The run's own summary, or why there is none to name.

    Examples
    --------
    >>> last_run("", list).name
    'NO_IDENTITY'
    """
    if not invocation:
        return Unknown.NO_IDENTITY
    summaries = read_summaries()
    if summaries is None:
        return Unknown.NO_JOURNAL
    own = (item.run for item in reversed(summaries) if item.invocation == invocation)
    return next(own, Unknown.NO_SUMMARY)
