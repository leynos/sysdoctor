"""Classify native agent turns for the ``sysdoctor`` dashboard.

The functions here are pure: they combine lifecycle evidence with a measured
write recency and never touch the filesystem or the clock, so every state
transition can be tested directly. Nothing in them proves that a process is
executing; the states describe what a transcript's metadata and write time
show.

This module imports nothing from ``sysdoctor``. ``transcripts`` reads the
evidence and calls ``turn_state``, ``claude`` applies ``abandoned_by_parent``
to a session's children, and ``agents`` counts the ``AGENT_STATES``.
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
    day ago is retained ``history`` rather than current activity. Without a
    write time, recency is unmeasured: an unfinished turn and an ended child
    are then ``unknown``.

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

    Examples
    --------
    A top-level turn is working while its transcript is being written, and
    quiet afterwards however long that lasts:

    >>> turn_state("unfinished", 30.0, "top")
    'working'
    >>> turn_state("unfinished", 90_000.0, "top")
    'quiet'

    A child is stale, or history once it has ended, after a day:

    >>> turn_state("unfinished", 90_000.0, "sub")
    'stale'
    >>> turn_state("finished", 90_000.0, "sub")
    'history'

    Without a write time, recency is not guessed:

    >>> turn_state("unfinished", None, "top")
    'unknown'
    """
    if evidence == "unfinished":
        return "unknown" if quiet is None else _unfinished_state(quiet, role)
    if role == "sub" and evidence in FINISHED_EVIDENCE:
        return _ended_child_state(evidence, quiet)
    return evidence


def _ended_child_state(evidence: str, quiet: float | None) -> str:
    """Keep a child's ending current for a day, then report it as history.

    Returns
    -------
    str
        The evidence, ``history``, or ``unknown`` without a write time.
    """
    if quiet is None:
        return "unknown"
    return "history" if quiet >= AGENT_HISTORY_SECONDS else evidence


def _unfinished_state(quiet: float, role: str) -> str:
    """Place an unfinished turn on the working, quiet and stale ladder.

    Returns
    -------
    str
        ``working``, ``stale`` (children only) or ``quiet``.
    """
    if quiet < AGENT_QUIET_SECONDS:
        return "working"
    if role == "sub" and quiet >= AGENT_HISTORY_SECONDS:
        return "stale"
    return "quiet"


def abandoned_by_parent(
    parent: tuple[str, float | None], child: tuple[str, float | None]
) -> bool:
    """Report an unfinished child that its finished parent outlived.

    Such a child was cancelled or abandoned; its retained transcript is not
    proof of running work.

    Parameters
    ----------
    parent : tuple[str, float | None]
        The parent's lifecycle evidence and last record time in epoch seconds.
    child : tuple[str, float | None]
        The child's lifecycle evidence and last record time in epoch seconds.

    Returns
    -------
    bool
        Whether the child should be reported as ``stale``. Records without a
        time cannot be ordered, so they never qualify.

    Examples
    --------
    >>> abandoned_by_parent(("finished", 20.0), ("unfinished", 10.0))
    True
    >>> abandoned_by_parent(("finished", 10.0), ("unfinished", 20.0))
    False

    Missing recency evidence never marks a child:

    >>> abandoned_by_parent(("finished", None), ("unfinished", 10.0))
    False
    """
    parent_evidence, parent_stamp = parent
    child_evidence, child_stamp = child
    return (
        parent_evidence in FINISHED_EVIDENCE
        and child_evidence == "unfinished"
        and parent_stamp is not None
        and child_stamp is not None
        and child_stamp <= parent_stamp
    )
