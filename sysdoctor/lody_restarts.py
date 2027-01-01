"""Read the Lody worker's restarts from the supervisor's own log lines.

``lody daemon-runner`` restarts its worker without the unit restarting, so the
unit's properties never show it. The evidence is in ``~/.lody/logs``: every
worker writes its version as it starts, so each start after the daemon's own
first one is a replacement. The runner's crash lines and the restart requests
say why. The line forms are those of Lody 0.122.0. The functions here are pure;
``lody_instance`` reads the logs, the journal and the cgroup counters.
"""

import dataclasses
import math
import operator
import re
import typing as typ

import sysdoctor.activity as activity_api

if typ.TYPE_CHECKING:
    import collections.abc as cabc

OOM_KILL = "OOM kill"
HEAP_BUDGET = "heap budget"
OOM_DURING_HEAP = "OOM kill during heap restart"
REMOTE_RESTART = "remote restart"
V8_EXHAUSTED = "V8 heap exhausted"
UNKNOWN = "unknown"
# A worker this close after the daemon's own start was launched with it.
LAUNCH_SECONDS = 60.0
# How long before a crash line the kernel's kill may be journalled, and how long
# after it the service manager's note about that kill may still arrive.
OOM_LEAD_SECONDS = 10.0
OOM_LAG_SECONDS = 2.0
# The service manager repeats a unit's OOM notice as it finishes a reload.
RELOAD_ECHO_SECONDS = 1.0
# Only lines written by these components count, so that the same words quoted
# inside another log message are not mistaken for an event.
_PREFIX = r"^\S+ \[[A-Z]+\] "
_RUNNER = _PREFIX + r"\[daemon-runner\] (?:\[[^\]]*\] )*"
# The report is the runner's own words, which it may publish more than once.
CRASH = re.compile(
    _RUNNER + r"(?P<report>(?:Worker crashed with exit code (?P<code>\w{1,16})"
    r"|Worker exhausted its V8 heap); retrying.*)"
)
SPAWNED = re.compile(_RUNNER + "CLI process spawned")
REMOTE = re.compile(_RUNNER + r"Worker requested remote restart; respawning")
LAUNCHED = re.compile(_RUNNER + r"Lody CLI v")
PLANNED = re.compile(
    _PREFIX + r"\[start\] .*Loro WebAssembly live heap stays over its limit"
    r".*then restarting"
)
STARTED = re.compile(_PREFIX + r"\[start\] Lody CLI v")


@dataclasses.dataclass(frozen=True, slots=True)
class Restart:
    """One restart of the worker: when it happened, in epoch seconds, and why."""

    at: float
    cause: str


@dataclasses.dataclass(frozen=True, slots=True)
class OomEvidence:
    """What shows that the kernel's OOM killer struck.

    ``kills`` are the journal's kill times. ``rose_during`` is the start and end
    of the sample window when the cgroup's ``oom_kill`` counter rose during it.
    """

    kills: cabc.Sequence[float] = ()
    rose_during: tuple[float, float] | None = None


def _exit_cause(code: str) -> str:
    """Name a crash by what the runner reported.

    Returns
    -------
    str
        ``exit code N`` for a status, or the runner's word, such as
        ``signal``.
    """
    return f"exit code {code}" if code.isdigit() else code


def _reported_exit(line: str) -> tuple[str, str] | None:
    """Read why the runner says its worker went.

    Returns
    -------
    tuple[str, str] | None
        The cause, and the crash report that a repeat would carry again, which
        is empty for a restart request. ``None`` for a line that reports no
        exit.
    """
    if REMOTE.match(line):
        return REMOTE_RESTART, ""
    if not (crash := CRASH.match(line)):
        return None
    code = crash["code"]
    cause = V8_EXHAUSTED if code is None else _exit_cause(code)
    return cause, crash["report"]


def _stamped_lines(text: str) -> list[tuple[float, str]]:
    """Date each distinct line, oldest first.

    Returns
    -------
    list[tuple[float, str]]
        Epoch seconds and the line. A line present in both a live log and its
        rotated archive appears once; undated lines are dropped.
    """
    stamped = []
    for line in dict.fromkeys(text.splitlines()):
        stamp = activity_api.line_timestamp(line)
        if stamp is not None:
            stamped.append((stamp, line))
    return sorted(stamped, key=operator.itemgetter(0))


def is_restart_line(line: str) -> bool:
    """Report whether a log line is one that ``parse_restarts`` reads.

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
    patterns = (CRASH, REMOTE, SPAWNED, LAUNCHED, PLANNED, STARTED)
    return any(pattern.match(line) for pattern in patterns)


@dataclasses.dataclass(slots=True)
class _History:
    """Follow the lines in order, keeping one restart for each replacement.

    ``launched`` is the daemon's start until its first worker has been seen,
    and ``is_launching`` is set between the runner's own first line and that
    worker's. ``is_heap_announced`` is set while the worker that announced a
    heap restart has not gone, and ``is_counted`` once the runner has reported
    an exit whose replacement has not started yet. ``reported`` is the last
    crash report, until another worker has been launched: the runner publishes
    a waiting retry again, in whatever phase it is then in.
    """

    launched: float | None = None
    is_launching: bool = False
    is_heap_announced: bool = False
    is_counted: bool = False
    reported: str = ""
    found: list[Restart] = dataclasses.field(default_factory=list)

    def read(self, stamp: float, line: str) -> None:
        """Take one line into account."""
        if PLANNED.match(line):
            self.is_heap_announced = True
        elif SPAWNED.match(line):
            self.reported = ""
        elif LAUNCHED.match(line):
            self.is_launching, self.is_heap_announced = True, False
            self.is_counted, self.reported = False, ""
        elif STARTED.match(line):
            self.reported = ""
            self._start(stamp)
        elif exited := _reported_exit(line):
            self._exit(stamp, *exited)

    def _exit(self, stamp: float, cause: str, report: str) -> None:
        """Count an exit that the runner reports, unless it is a repeat."""
        if report and report == self.reported:
            return
        # The runner writes these once the old worker has gone.
        if self.is_heap_announced:
            cause = HEAP_BUDGET
        self.found.append(Restart(stamp, cause))
        self.is_counted, self.reported = True, report
        self.is_heap_announced = self.is_launching = False

    def _start(self, stamp: float) -> None:
        """Count a worker start that is neither counted nor the daemon's own."""
        age = None if self.launched is None else stamp - self.launched
        is_first = age is not None and 0 <= age <= LAUNCH_SECONDS
        if self.is_heap_announced:
            self.found.append(Restart(stamp, HEAP_BUDGET))
        elif not (self.is_counted or self.is_launching or is_first):
            self.found.append(Restart(stamp, UNKNOWN))
        if age is not None and age >= 0:
            self.launched = None
        self.is_heap_announced = self.is_counted = self.is_launching = False


def parse_restarts(
    text: str, since: float, launched: float | None = None
) -> list[Restart]:
    """Find the restarts that Lody's log lines record.

    An exit that the runner reports, a crash or a remote restart request, is
    one restart, dated by that line whether or not a new worker has started,
    and the start that follows it adds nothing. The same crash report again,
    with no spawn or start between, is the same exit. A heap restart that the worker
    announced is one with the exit or the start that follows, and is not a
    restart until then. A worker start that nothing explains is one too, with
    an unknown cause, unless it is the first after the daemon's own start.

    Parameters
    ----------
    text : str
        Log lines, each led by an ISO 8601 UTC timestamp.
    since : float
        Epoch seconds before which restarts are not returned.
    launched : float | None
        When the daemon started, which marks its first worker when the
        runner's own line is missing.

    Returns
    -------
    list[Restart]
        Restarts at or after ``since``, oldest first.

    Examples
    --------
    >>> line = (
    ...     "2026-01-02T03:04:05.000Z [INFO] [daemon-runner] "
    ...     "Worker crashed with exit code 134; retrying in 1s"
    ... )
    >>> [restart.cause for restart in parse_restarts(line, 0.0)]
    ['exit code 134']
    """
    history = _History(launched)
    for stamp, line in _stamped_lines(text):
        history.read(stamp, line)
    return [restart for restart in history.found if restart.at >= since]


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
    >>> attribute([Restart(105.0, "signal")], OomEvidence(kills=(100.0,)))
    [Restart(at=105.0, cause='OOM kill')]
    """
    return [
        Restart(
            restart.at,
            OOM_DURING_HEAP if restart.cause == HEAP_BUDGET else OOM_KILL,
        )
        if restart.cause != REMOTE_RESTART and _was_oom(restart.at, evidence)
        else restart
        for restart in restarts
    ]
