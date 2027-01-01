"""Count the Lody worker's restarts from typed events, and say why each was.

``lody daemon-runner`` restarts its worker without the unit restarting, so the
unit's properties never show it. Each worker start after the daemon's own first
one is a replacement, and the runner's exits and restart requests say why.
``lody_log_lines`` turns Lody's log lines into the events read here. This module
is pure: no file, clock, log format or import from ``sysdoctor``;
``lody_instance`` gathers the evidence and passes every time in.
"""

import dataclasses
import math
import operator
import typing as typ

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


@dataclasses.dataclass(frozen=True, slots=True)
class RunnerStarted:
    """The runner began: the daemon's own start."""

    at: float


@dataclasses.dataclass(frozen=True, slots=True)
class WorkerSpawned:
    """The runner launched a worker process."""

    at: float


@dataclasses.dataclass(frozen=True, slots=True)
class WorkerStarted:
    """A worker ran far enough to say so."""

    at: float


@dataclasses.dataclass(frozen=True, slots=True)
class HeapRestartAnnounced:
    """A worker said that it will restart to reclaim its heap."""

    at: float


@dataclasses.dataclass(frozen=True, slots=True)
class WorkerExited:
    """The runner said that its worker went, or asked to be replaced.

    ``report`` is the runner's own words for an exit that it may report again;
    it is empty for one that it reports once.
    """

    at: float
    cause: str
    report: str = ""


type Event = (
    RunnerStarted | WorkerSpawned | WorkerStarted | HeapRestartAnnounced | WorkerExited
)


@dataclasses.dataclass(slots=True)
class _History:
    """Follow the events in order, keeping one restart for each replacement.

    ``launched`` is the daemon's start until its first worker has been seen,
    and ``is_launching`` is set between the runner's own start and that
    worker's. ``is_heap_announced`` is set while the worker that announced a
    heap restart has not gone, and ``is_counted`` once the runner has reported
    an exit whose replacement has not started yet. ``reported`` is the last
    exit report, until another worker has been launched: the runner publishes
    a waiting retry again, in whatever phase it is then in.
    """

    launched: float | None = None
    is_launching: bool = False
    is_heap_announced: bool = False
    is_counted: bool = False
    reported: str = ""
    found: list[Restart] = dataclasses.field(default_factory=list)

    def read(self, event: Event) -> None:
        """Take one event into account."""
        match event:
            case HeapRestartAnnounced():
                self.is_heap_announced = True
            case WorkerSpawned():
                self.reported = ""
            case RunnerStarted():
                self.is_launching, self.is_heap_announced = True, False
                self.is_counted, self.reported = False, ""
            case WorkerStarted(at):
                self.reported = ""
                self._start(at)
            case WorkerExited(at, cause, report):
                self._exit(at, cause, report)

    def _exit(self, at: float, cause: str, report: str) -> None:
        """Count an exit that the runner reports, unless it is a repeat."""
        if report and report == self.reported:
            return
        # The runner writes these once the old worker has gone.
        if self.is_heap_announced:
            cause = HEAP_BUDGET
        self.found.append(Restart(at, cause))
        self.is_counted, self.reported = True, report
        self.is_heap_announced = self.is_launching = False

    def _start(self, at: float) -> None:
        """Count a worker start that is neither counted nor the daemon's own."""
        age = None if self.launched is None else at - self.launched
        is_first = age is not None and 0 <= age <= LAUNCH_SECONDS
        if self.is_heap_announced:
            self.found.append(Restart(at, HEAP_BUDGET))
        elif not (self.is_counted or self.is_launching or is_first):
            self.found.append(Restart(at, UNKNOWN))
        if age is not None and age >= 0:
            self.launched = None
        self.is_heap_announced = self.is_counted = self.is_launching = False


def find_restarts(
    events: cabc.Iterable[Event], since: float, launched: float | None = None
) -> list[Restart]:
    """Find the restarts that these events record.

    An exit that the runner reports, a crash or a remote restart request, is
    one restart, dated by that report whether or not a new worker has started,
    and the start that follows it adds nothing. The same exit report again,
    with no spawn or start between, is the same exit. A heap restart that the
    worker announced is one with the exit or the start that follows, and is not
    a restart until then. A worker start that nothing explains is one too, with
    an unknown cause, unless it is the first after the daemon's own start.

    Parameters
    ----------
    events : collections.abc.Iterable[Event]
        What the logs record, in any order.
    since : float
        Epoch seconds before which restarts are not returned.
    launched : float | None
        When the daemon started, which marks its first worker when the
        runner's own start is missing.

    Returns
    -------
    list[Restart]
        Restarts at or after ``since``, oldest first.

    Examples
    --------
    >>> find_restarts([WorkerExited(5.0, "signal")], 0.0)
    [Restart(at=5.0, cause='signal')]
    """
    history = _History(launched)
    for event in sorted(events, key=operator.attrgetter("at")):
        history.read(event)
    return [restart for restart in history.found if restart.at >= since]


def started_with_daemon(
    daemon: float | None,
    worker: float | None,
    restarts: cabc.Sequence[Restart] | None,
    day_start: float,
) -> bool:
    """Report whether this is still the worker that the daemon launched.

    Only a whole scan that covers the daemon's life can show it: one that
    began before today, or restarts since, leave it unshown.

    Parameters
    ----------
    daemon : float | None
        When the daemon started.
    worker : float | None
        When the running worker started.
    restarts : collections.abc.Sequence[Restart] | None
        Today's restarts, or ``None`` when some may be missing.
    day_start : float
        Local midnight, from which the restarts are counted.

    Returns
    -------
    bool
        Whether the worker started with the daemon and was not replaced.

    Examples
    --------
    >>> started_with_daemon(100.0, 101.0, [], day_start=0.0)
    True
    """
    if daemon is None or worker is None:
        return False
    if restarts is None or daemon < day_start:
        return False
    if worker - daemon > LAUNCH_SECONDS:
        return False
    return not any(restart.at >= daemon for restart in restarts)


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
