"""Present one Lody observation as the ``Lody instance`` row and JSON.

Both are functions of the ``Instance`` alone: they probe nothing and read no
clock, and express its times in the local zone.
"""

import datetime as dt
import typing as typ

import sysdoctor.lody_events as events_api
import sysdoctor.lody_instance as instance_api
import sysdoctor.lody_kills as kills_api
import sysdoctor.lody_worker as worker_api

# Restarts whose times the row lists; the count covers the whole day.
LISTED_RESTARTS = 3
STAMP_FORMAT = "%a %Y-%m-%d %H:%M:%S %Z"
# The words for each named cause, as the issue and JSON give them.
CAUSE_WORDS = {
    events_api.Cause.OOM_KILL: "OOM kill",
    events_api.Cause.HEAP_BUDGET: "heap budget",
    events_api.Cause.OOM_DURING_HEAP: "OOM kill during heap restart",
    events_api.Cause.REMOTE_RESTART: "remote restart",
    events_api.Cause.V8_EXHAUSTED: "V8 heap exhausted",
    events_api.Cause.UNKNOWN: "unknown",
    events_api.Cause.SIGNAL: "signal",
}
PROBLEM_WORDS = {
    instance_api.Problem.NOT_RUNNING: "worker not running",
    instance_api.Problem.UNIT_UNQUERIED: (
        "worker unknown: the unit could not be queried"
    ),
}
# The words for each gap in the journal's evidence; a whole read has none.
GAP_WORDS = {
    kills_api.JournalGap.UNAVAILABLE: "unavailable",
    kills_api.JournalGap.INCOMPLETE: "incomplete",
    kills_api.JournalGap.CHECK_FAILED: "cannot tell: reload check failed",
    kills_api.JournalGap.NO_RELOAD_RECORD: "cannot tell: no reload record",
}


def _moment(stamp: float) -> dt.datetime:
    """Express epoch seconds in local time.

    Returns
    -------
    datetime.datetime
        The aware local time.
    """
    return dt.datetime.fromtimestamp(stamp, dt.UTC).astimezone()


def cause_words(cause: events_api.ExitCause) -> str:
    """Word why a worker was replaced.

    Parameters
    ----------
    cause : sysdoctor.lody_events.ExitCause
        A named cause, an exit status, or an end the package does not know.

    Returns
    -------
    str
        The words of the row and of JSON.

    Examples
    --------
    >>> cause_words(events_api.ExitStatus(137))
    'exit code 137'
    """
    match cause:
        case events_api.ExitStatus(status):
            return f"exit code {status}"
        case events_api.UnrecognizedExit(word):
            return word
        case _:
            return CAUSE_WORDS[cause]


def worker_words(reason: worker_api.Reason | None) -> str:
    """Word why the worker lookup named no process.

    Parameters
    ----------
    reason : sysdoctor.lody_worker.Reason | None
        The lookup's reason.

    Returns
    -------
    str
        The words that the instance and memory rows give.

    Examples
    --------
    >>> worker_words(worker_api.SeveralWorkers("7", 2))
    'Lody runner (PID 7) has 2 worker processes; it may be restarting'
    """
    match reason:
        case worker_api.CommandLineUnreadable(pid):
            return f"procfs unreadable: cannot read the command line of PID {pid}"
        case worker_api.TableUnreadable(error):
            return f"procfs unreadable: cannot scan the process table ({error})"
        case worker_api.LookupIncomplete(runner, hidden, limit):
            gaps = [f"procfs unreadable: {hidden} process entries"] if hidden else []
            if limit is not None:
                gaps.append(f"scan stopped at {limit} entries")
            return (
                f"Lody runner (PID {runner}) worker lookup incomplete "
                f"({'; '.join(gaps)}), so no worker is named"
            )
        case worker_api.SeveralWorkers(runner, count):
            detail = f"{count} worker processes"
        case worker_api.NoWorker(runner):
            detail = "no worker process"
        case None:
            return "no reason recorded"
    return f"Lody runner (PID {runner}) has {detail}; it may be restarting"


def _problem_words(problem: instance_api.WorkerProblem) -> str:
    """Word why no worker is named.

    Returns
    -------
    str
        The worker phrase of the row.
    """
    if isinstance(problem, instance_api.Problem):
        return PROBLEM_WORDS[problem]
    return f"worker unknown: {worker_words(problem)}"


def _worker_text(instance: instance_api.Instance) -> str:
    """Say when the worker started, or why none is named.

    Returns
    -------
    str
        The worker phrase of the row.
    """
    if instance.worker is None:
        return _problem_words(instance.problem)
    started = instance.worker_started
    if started is None:
        return "worker start time unavailable"
    if instance.is_first_worker:
        return "worker started with the daemon"
    return f"worker started {_moment(started).strftime(STAMP_FORMAT)}"


def _restarts_text(instance: instance_api.Instance) -> str:
    """Count today's restarts and list the latest ones with their causes.

    Returns
    -------
    str
        A parenthesized note led by a space.
    """
    restarts = instance.restarts
    if restarts is None:
        return " (restarts today unavailable: Lody logs could not be read)"
    if not restarts:
        if instance.is_partial:
            return " (no restart seen today; Lody logs only partly read)"
        return " (0 restarts today)"
    count = f"{'at least ' if instance.is_partial else ''}{len(restarts)}"
    noun = "restart" if len(restarts) == 1 else "restarts"
    listed = ", ".join(
        f"{_moment(restart.at):%H:%M} {cause_words(restart.cause)}"
        for restart in restarts[-LISTED_RESTARTS:]
    )
    words = GAP_WORDS.get(instance.journal_gap)
    gap = f"; OOM journal {words}" if words else ""
    return f" ({count} {noun} today: {listed}{gap})"


def render(instance: instance_api.Instance) -> str:
    """Render the ``Lody instance`` row.

    Parameters
    ----------
    instance : sysdoctor.lody_instance.Instance
        The observation to present.

    Returns
    -------
    str
        The daemon and worker starts, today's restarts and the counter note.

    Examples
    --------
    >>> from sysdoctor.lody_instance import Instance
    >>> render(Instance()).split("; ")[:2]
    ['daemon started unknown', 'worker not running (0 restarts today)']
    """
    return (
        f"daemon started {instance.unit_started or 'unknown'}; "
        f"{_worker_text(instance)}{_restarts_text(instance)}; "
        "limit events are cumulative for the current cgroup, not rates"
    )


def _iso(stamp: float | None) -> str | None:
    """Render an optional time for JSON.

    Returns
    -------
    str | None
        Local ISO 8601 with a UTC offset, or ``None``.
    """
    return None if stamp is None else _moment(stamp).isoformat(timespec="seconds")


def as_json(instance: instance_api.Instance) -> dict[str, typ.Any]:
    """Present the observation as the ``lody`` object of ``--json``.

    Parameters
    ----------
    instance : sysdoctor.lody_instance.Instance
        The observation to present.

    Returns
    -------
    dict[str, typing.Any]
        ``daemon_started``, ``oom_journal_gap`` and ``worker``; unobserved
        values are ``None``, so a failed read is never an empty restart list.
        The gap is ``None`` when the journal's evidence was whole or not needed.

    Examples
    --------
    >>> from sysdoctor.lody_instance import Instance
    >>> as_json(Instance())["worker"]["restarts"]
    []
    """
    restarts = instance.restarts
    return {
        "daemon_started": _iso(instance.daemon_started),
        "oom_journal_gap": GAP_WORDS.get(instance.journal_gap),
        "worker": {
            "pid": instance.worker,
            "started": _iso(instance.worker_started),
            "restarts": None
            if restarts is None
            else [
                {"at": _iso(item.at), "cause": cause_words(item.cause)}
                for item in restarts
            ],
            "restarts_complete": restarts is not None and not instance.is_partial,
        },
    }
