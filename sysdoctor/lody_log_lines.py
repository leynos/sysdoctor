"""Turn Lody's log lines into the events that ``lody_restarts`` reads.

The evidence is in ``~/.lody/logs``: every worker writes its version as it
starts, and the runner writes its spawns, crash reports and restart requests.
The line forms are those of Lody 0.122.0. Only lines written by these
components count, so that the same words quoted inside another log message are
not mistaken for an event.
"""

import re

import sysdoctor.activity as activity_api
import sysdoctor.lody_events as events_api
import sysdoctor.lody_restarts as restarts_api

_PREFIX = r"^\S+ \[[A-Z]+\] "
_RUNNER = _PREFIX + r"\[daemon-runner\] (?:\[[^\]]*\] )*"
# The report, the runner's own words, serves as the key of a repeated one.
CRASH = re.compile(
    _RUNNER + r"(?P<report>(?:Worker crashed with exit code (?P<code>\w{1,16})"
    r"|Worker exhausted its V8 heap); retrying.*)"
)
REMOTE = re.compile(_RUNNER + r"Worker requested remote restart; respawning")
SPAWNED = re.compile(_RUNNER + "CLI process spawned")
LAUNCHED = re.compile(_RUNNER + r"Lody CLI v")
PLANNED = re.compile(
    _PREFIX + r"\[start\] .*Loro WebAssembly live heap stays over its limit"
    r".*then restarting"
)
STARTED = re.compile(_PREFIX + r"\[start\] Lody CLI v")
# The lines that say no more than that something happened.
_MARKS = (
    (PLANNED, events_api.HeapRestartAnnounced),
    (SPAWNED, events_api.WorkerSpawned),
    (LAUNCHED, events_api.RunnerStarted),
    (STARTED, events_api.WorkerStarted),
)


def is_restart_line(line: str) -> bool:
    """Report whether a log line is one that ``read_events`` reads.

    Parameters
    ----------
    line : str
        One log line.

    Returns
    -------
    bool
        Whether it records a crash, a restart request, a spawn, or the start
        of the runner or a worker.

    Examples
    --------
    >>> is_restart_line("2026-01-02T03:04:05.000Z [INFO] [agent] done")
    False
    """
    patterns = (CRASH, REMOTE, *(pattern for pattern, _ in _MARKS))
    return any(pattern.match(line) for pattern in patterns)


def _exit_cause(code: str | None) -> str:
    """Name a crash by what the runner reported.

    Returns
    -------
    str
        ``exit code N`` for a status, the runner's word, such as ``signal``,
        or that the V8 heap ran out, for which it names no code.
    """
    if code is None:
        return restarts_api.V8_EXHAUSTED
    return f"exit code {code}" if code.isdigit() else code


def _event(at: float, line: str) -> events_api.Event | None:
    """Read what one dated line records.

    Returns
    -------
    sysdoctor.lody_events.Event | None
        The event, or ``None`` for a line that records none.
    """
    if REMOTE.match(line):
        return events_api.WorkerExited(at, restarts_api.REMOTE_RESTART)
    if crash := CRASH.match(line):
        cause = _exit_cause(crash["code"])
        return events_api.WorkerExited(at, cause, crash["report"])
    return next((kind(at) for pattern, kind in _MARKS if pattern.match(line)), None)


def read_events(text: str) -> list[events_api.Event]:
    """Read the events that these log lines record, oldest first.

    Parameters
    ----------
    text : str
        Log lines, each led by an ISO 8601 UTC timestamp.

    Returns
    -------
    list[sysdoctor.lody_events.Event]
        One event for each distinct dated line that records one: a line in
        both a live log and its rotated archive is read once.

    Examples
    --------
    >>> line = (
    ...     "2026-01-02T03:04:05.000Z [INFO] [daemon-runner] "
    ...     "Worker crashed with exit code 134; retrying in 1s"
    ... )
    >>> [event.cause for event in read_events(line)]
    ['exit code 134']
    """
    events = []
    for line in dict.fromkeys(text.splitlines()):
        at = activity_api.line_timestamp(line)
        if at is not None and (event := _event(at, line)):
            events.append(event)
    return sorted(events, key=lambda event: event.at)
