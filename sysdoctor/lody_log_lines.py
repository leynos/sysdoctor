"""Turn Lody's log lines into the events that ``lody_restarts`` reads.

The evidence is in ``~/.lody/logs``: every worker writes its version as it
starts, and the runner writes its spawns, crash reports and restart requests.
The line forms are those of Lody 0.122.0. Only lines written by these
components count, so that the same words quoted inside another log message are
not mistaken for an event.
"""

import re

import sysdoctor.lody_events as events_api
import sysdoctor.log_stamps as stamps_api

_PREFIX = r"^\S+ \[[A-Z]+\] "
_RUNNER = _PREFIX + r"\[daemon-runner\] (?:\[[^\]]*\] )*"
CRASH = re.compile(
    _RUNNER + r"(?:Worker crashed with exit code (?P<code>\w{1,16})"
    r"|Worker exhausted its V8 heap); retrying(?: in (?P<delay>\d{1,9})s)?"
)
# The exit that trips a failure limit, written in place of its retry line.
FATAL = re.compile(
    _RUNNER + r"Fatal: CLI (?:failed|exhausted its V8 heap) \d{1,9} times within"
    r" \d{1,9} minutes: (?:Worker crashed with exit code (?P<code>\w{1,16})"
    r"|Worker exhausted its V8 heap)$"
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
    patterns = (CRASH, FATAL, REMOTE, *(pattern for pattern, _ in _MARKS))
    return any(pattern.match(line) for pattern in patterns)


def _exit_cause(code: str | None) -> events_api.ExitCause:
    """Translate what the runner reported about a crash.

    Returns
    -------
    sysdoctor.lody_events.ExitCause
        The exit status, an end by signal, the runner's word when it is neither,
        or that the V8 heap ran out, for which it names no code.
    """
    if code is None:
        return events_api.Cause.V8_EXHAUSTED
    if code == "signal":
        return events_api.Cause.SIGNAL
    if code.isascii() and code.isdigit():
        return events_api.ExitStatus(int(code))
    return events_api.UnrecognizedExit(code)


def _event(at: float, line: str) -> events_api.Event | None:
    """Read what one dated line records.

    Returns
    -------
    sysdoctor.lody_events.Event | None
        The event, or ``None`` for a line that records none.
    """
    if REMOTE.match(line):
        return events_api.RestartRequested(at)
    if crash := CRASH.match(line):
        delay = int(crash["delay"]) if crash["delay"] else None
        return events_api.RetryPublished(at, _exit_cause(crash["code"]), delay)
    if fatal := FATAL.match(line):
        return events_api.FatalPublished(at, _exit_cause(fatal["code"]))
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
    [ExitStatus(status=134)]
    """
    events = []
    for line in dict.fromkeys(text.splitlines()):
        at = stamps_api.line_timestamp(line)
        if at is not None and (event := _event(at, line)):
            events.append(event)
    return sorted(events, key=lambda event: event.at)
