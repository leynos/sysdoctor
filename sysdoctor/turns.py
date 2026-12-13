"""Classify native agent turns for the ``sysdoctor`` dashboard.

The functions here are pure: they combine lifecycle evidence with a measured
write recency and never touch the filesystem or the clock, so every state
transition can be tested directly. Nothing in them proves that a process is
executing; the states describe what a transcript's metadata and write time
show.
"""

# An unfinished turn whose transcript has been written this recently is
# reported as working; quieter ones may be in a long tool call or dead.
AGENT_QUIET_SECONDS = 600
# Child transcripts quiet or ended for this long are history, not activity.
AGENT_HISTORY_SECONDS = 86400
AGENT_STATES = (
    "working",
    "quiet",
    "stale",
    "finished",
    "ended_early",
    "history",
    "unknown",
)
FINISHED_EVIDENCE = frozenset({"finished", "ended_early"})


def turn_state(evidence: str, quiet: float | None, role: str) -> str:
    """Combine lifecycle evidence with the transcript's write recency.

    An unfinished turn is ``working`` only while its transcript is still being
    written; otherwise it is ``quiet``, because a long tool call, an
    interruption and a dead process all look the same from the transcript. A
    child that has been quiet for a day is ``stale``, and a child that ended a
    day ago is retained ``history`` rather than current activity.

    Parameters
    ----------
    evidence : str
        ``unfinished``, ``finished``, ``ended_early`` or ``unknown``.
    quiet : float | None
        Seconds since the transcript was last written, or no evidence.
    role : str
        ``top`` for a live process's turn, ``sub`` for a retained child.

    Returns
    -------
    str
        One of ``AGENT_STATES``.
    """
    if evidence == "unfinished":
        return _unfinished_state(quiet, role)
    if role == "sub" and evidence in FINISHED_EVIDENCE:
        return "history" if _is_day_old(quiet) else evidence
    return evidence


def _is_day_old(quiet: float | None) -> bool:
    """Report whether a transcript has been silent for the retention period.

    Returns
    -------
    bool
        Whether a write time is known and at least a day old.
    """
    return quiet is not None and quiet >= AGENT_HISTORY_SECONDS


def _is_abandoned(quiet: float | None) -> bool:
    """Report whether a child's silence is unknown or a day long.

    Returns
    -------
    bool
        Whether no write time is known, or it is at least a day old.
    """
    return quiet is None or _is_day_old(quiet)


def _unfinished_state(quiet: float | None, role: str) -> str:
    """Place an unfinished turn on the working, quiet and stale ladder.

    Returns
    -------
    str
        ``working``, ``stale`` (children only) or ``quiet``.
    """
    if quiet is not None and quiet < AGENT_QUIET_SECONDS:
        return "working"
    if role == "sub" and _is_abandoned(quiet):
        return "stale"
    return "quiet"


def abandoned_by_parent(parent: tuple[str, str], child: tuple[str, str]) -> bool:
    """Report an unfinished child that its finished parent outlived.

    Such a child was cancelled or abandoned; its retained transcript is not
    proof of running work.

    Parameters
    ----------
    parent : tuple[str, str]
        The parent's lifecycle evidence and last record timestamp.
    child : tuple[str, str]
        The child's lifecycle evidence and last record timestamp.

    Returns
    -------
    bool
        Whether the child should be reported as ``stale``.
    """
    parent_evidence, parent_stamp = parent
    child_evidence, child_stamp = child
    return (
        parent_evidence in FINISHED_EVIDENCE
        and child_evidence == "unfinished"
        and child_stamp <= parent_stamp
    )
