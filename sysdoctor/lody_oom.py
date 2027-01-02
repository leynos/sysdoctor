"""Attribute restarts to the kernel's OOM killer.

The unit's journal and the rise of its cgroup's ``oom_kill`` counter show when
the killer struck: a crash or an unexplained start close to that is its doing.
"""

import dataclasses
import typing as typ

import sysdoctor.lody_events as events_api
from sysdoctor.lody_restarts import Restart

if typ.TYPE_CHECKING:
    import collections.abc as cabc

# How long before a crash line the kernel's kill may be journalled, and how long
# after it the service manager's note about that kill may still arrive.
OOM_LEAD_SECONDS = 10.0
OOM_LAG_SECONDS = 2.0


@dataclasses.dataclass(frozen=True, slots=True)
class OomEvidence:
    """What shows that the kernel's OOM killer struck.

    ``kills`` are the journal's kill times. ``rose_during`` is the start and end
    of the sample window when the cgroup's ``oom_kill`` counter rose during it.
    """

    kills: cabc.Sequence[float] = ()
    rose_during: tuple[float, float] | None = None


def _was_oom(at: float, evidence: OomEvidence) -> bool:
    """Report whether the evidence places an OOM kill at this crash.

    A kill inside a window explains only a crash logged from just before the
    window opened until the usual lead time after it closed.

    Returns
    -------
    bool
        Whether a journalled kill, or the window in which the counter rose, is
        close enough to the crash.
    """
    kills = [(kill, kill) for kill in evidence.kills]
    if evidence.rose_during is not None:
        kills.append(evidence.rose_during)
    return any(
        first - OOM_LAG_SECONDS <= at <= last + OOM_LEAD_SECONDS
        for first, last in kills
    )


def attribute(restarts: list[Restart], evidence: OomEvidence) -> list[Restart]:
    """Relabel the crashes that the OOM killer caused.

    Parameters
    ----------
    restarts : list[Restart]
        Restarts as the logs describe them.
    evidence : OomEvidence
        Journal and cgroup evidence of kills.

    Returns
    -------
    list[Restart]
        The same restarts. A kill explains a crash or an unexplained start, and
        also a planned restart that had not finished when it struck. A restart
        that someone requested keeps its cause.

    Examples
    --------
    >>> from sysdoctor.lody_events import Cause
    >>> crash = Restart(105.0, Cause.SIGNAL)
    >>> attribute([crash], OomEvidence(kills=(100.0,)))[0].cause.name
    'OOM_KILL'
    """
    return [
        Restart(
            restart.at,
            events_api.Cause.OOM_DURING_HEAP
            if restart.cause is events_api.Cause.HEAP_BUDGET
            else events_api.Cause.OOM_KILL,
        )
        if restart.cause is not events_api.Cause.REMOTE_RESTART
        and _was_oom(restart.at, evidence)
        else restart
        for restart in restarts
    ]
