"""Count the Lody worker's restarts from typed events, and say why each was.

``lody daemon-runner`` restarts its worker without the unit restarting, so the
unit's properties never show it. Each worker start after the daemon's own first
one is a replacement, and the runner's exits and restart requests say why.
``lody_log_lines`` turns Lody's log lines into the ``lody_events`` read here, and
``lody_kills`` says which journal notices are kills. It is pure: no file, clock
or log format, and it imports nothing from ``sysdoctor`` but those event types.
``lody_instance`` gathers the evidence and passes every time in.
"""

import dataclasses
import enum
import operator
import typing as typ

import sysdoctor.lody_events as events_api

if typ.TYPE_CHECKING:
    import collections.abc as cabc

# A worker this close after the daemon's own start was launched with it.
LAUNCH_SECONDS = 60.0
# How long before a crash line the kernel's kill may be journalled, and how long
# after it the service manager's note about that kill may still arrive.
OOM_LEAD_SECONDS = 10.0
OOM_LAG_SECONDS = 2.0
# How long before midnight a planned restart may have been announced.
ANNOUNCE_SECONDS = 3600.0


@dataclasses.dataclass(frozen=True, slots=True)
class Restart:
    """One restart of the worker: when it happened, in epoch seconds, and why."""

    at: float
    cause: events_api.ExitCause


@dataclasses.dataclass(frozen=True, slots=True)
class OomEvidence:
    """What shows that the kernel's OOM killer struck.

    ``kills`` are the journal's kill times. ``rose_during`` is the start and end
    of the sample window when the cgroup's ``oom_kill`` counter rose during it.
    """

    kills: cabc.Sequence[float] = ()
    rose_during: tuple[float, float] | None = None


@dataclasses.dataclass(slots=True)
class _History:
    """Follow the events in order, keeping one restart for each replacement.

    ``launched`` is the daemon's start until its first worker has been seen,
    and ``is_launching`` is set between the runner's own start and that
    worker's. ``is_heap_announced`` is set while the worker that announced a
    heap restart has not gone, and ``is_counted`` once the runner has reported
    an exit whose replacement has not started yet. ``waiting`` is the cause and
    delay of the last retry published, until another worker has been launched:
    the runner publishes a waiting retry again, in whatever phase it is then
    in. ``has_witness`` is set once what follows is certainly of the day being
    counted; until then no restart is kept.
    """

    launched: float | None = None
    has_witness: bool = True
    is_launching: bool = False
    is_heap_announced: bool = False
    is_counted: bool = False
    waiting: tuple[events_api.ExitCause, int | None] | None = None
    found: list[Restart] = dataclasses.field(default_factory=list)

    def read(self, event: events_api.Event) -> None:
        """Take one event into account."""
        match event:
            case events_api.HeapRestartAnnounced():
                self.is_heap_announced = True
            case events_api.WorkerSpawned():
                self.waiting = None
            case events_api.RunnerStarted():
                self.is_launching, self.is_heap_announced = True, False
                self.is_counted, self.waiting = False, None
            case events_api.WorkerStarted(at):
                self.waiting = None
                self._start(at)
            case events_api.RetryPublished(at, cause, delay):
                self._published(at, cause, delay)
            case events_api.RestartRequested(at):
                self.waiting = None
                self._exit(at, events_api.Cause.REMOTE_RESTART)

    def _published(
        self, at: float, cause: events_api.ExitCause, delay: int | None
    ) -> None:
        """Count a published retry unless it is the one already waiting.

        Only a new worker can exit again, so the same cause and delay with no
        spawn or start between is the same exit. The delay keeps two exits
        apart when a spawn line is missing from the logs.
        """
        if self.waiting == (cause, delay):
            return
        self.waiting = (cause, delay)
        self._exit(at, cause)

    def _exit(self, at: float, cause: events_api.ExitCause) -> None:
        """Count an exit that the runner reports."""
        # The runner writes these once the old worker has gone. A heap restart
        # exits with status 1, so a request during its drain is a request.
        if self.is_heap_announced and cause is not events_api.Cause.REMOTE_RESTART:
            cause = events_api.Cause.HEAP_BUDGET
        self._keep(at, cause)
        self.is_counted = True
        self.is_heap_announced = self.is_launching = False

    def _keep(self, at: float, cause: events_api.ExitCause) -> None:
        """List a restart, unless its old worker may have gone before today."""
        if self.has_witness:
            self.found.append(Restart(at, cause))

    def _start(self, at: float) -> None:
        """Count a worker start that is neither counted nor the daemon's own."""
        age = None if self.launched is None else at - self.launched
        is_first = age is not None and 0 <= age <= LAUNCH_SECONDS
        cause = None
        if self.is_heap_announced:
            cause = events_api.Cause.HEAP_BUDGET
        elif not (self.is_counted or self.is_launching or is_first):
            cause = events_api.Cause.UNKNOWN
        if cause is not None:
            self._keep(at, cause)
        if age is not None and age >= 0:
            self.launched = None
        self.is_heap_announced = self.is_counted = self.is_launching = False


def find_restarts(
    events: cabc.Iterable[events_api.Event],
    since: float,
    launched: float | None = None,
    *,
    is_partial: bool = False,
) -> list[Restart]:
    """Find the restarts that these events record.

    An exit that the runner reports, a crash or a remote restart request, is
    one restart, dated by that report whether or not a new worker has started,
    and the start that follows it adds nothing. The same retry published again,
    with no spawn or start between, is the same exit. A heap restart that the
    worker announced is one with the exit or the start that follows, and is not
    a restart until then; a restart request that follows keeps its own cause. A
    worker start that nothing explains is one too, with an unknown cause,
    unless it is the first after the daemon's own start.

    On a partial scan a crash report or a start counts only after an earlier
    line from ``since`` on, though it still explains what follows: a report may
    repeat an older one at any delay. A spawn line is no such line, as it may
    belong to the same replacement. A restart request counts by its own line.

    Parameters
    ----------
    events : collections.abc.Iterable[sysdoctor.lody_events.Event]
        What the logs record, in any order.
    since : float
        Epoch seconds before which restarts are not returned.
    launched : float | None
        When the daemon started, which marks its first worker when the
        runner's own start is missing.
    is_partial : bool
        Whether some lines may not have been read.

    Returns
    -------
    list[Restart]
        Restarts at or after ``since``, oldest first.

    Examples
    --------
    >>> from sysdoctor.lody_events import ExitStatus, RetryPublished
    >>> find_restarts([RetryPublished(5.0, ExitStatus(1), 4)], 0.0)
    [Restart(at=5.0, cause=ExitStatus(status=1))]
    """
    history = _History(launched, has_witness=not is_partial)
    for event in sorted(events, key=operator.attrgetter("at")):
        # A restart request is written once, so its own line dates it.
        if isinstance(event, events_api.RestartRequested) and event.at >= since:
            history.has_witness = True
        history.read(event)
        if event.at >= since and not isinstance(event, events_api.WorkerSpawned):
            history.has_witness = True
    return [restart for restart in history.found if restart.at >= since]


def read_from(day_start: float) -> float:
    """Say how far back the logs must be read to count a day's restarts.

    A heap restart announced just before midnight happens after it.

    Parameters
    ----------
    day_start : float
        Local midnight, from which the restarts are counted.

    Returns
    -------
    float
        The oldest moment a log may have been last written and still matter.

    Examples
    --------
    >>> read_from(7200.0)
    3600.0
    """
    return day_start - ANNOUNCE_SECONDS


def infers_first_worker(
    daemon: float | None,
    worker: float | None,
    restarts: cabc.Sequence[Restart] | None,
    day_start: float,
) -> bool:
    """Infer whether this is still the worker that the daemon launched.

    Nothing here traces the process's lineage. The inference rests on two
    things: the worker started within ``LAUNCH_SECONDS`` of the daemon, and a
    whole scan of the daemon's life records no restart since. A daemon that
    began before today, or a scan that may have missed some, allows neither.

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
        Whether the evidence points to the daemon's first worker.

    Examples
    --------
    >>> infers_first_worker(100.0, 101.0, [], day_start=0.0)
    True
    """
    if daemon is None or worker is None:
        return False
    if restarts is None or daemon < day_start:
        return False
    if worker - daemon > LAUNCH_SECONDS:
        return False
    return not any(restart.at >= daemon for restart in restarts)


class Coverage(enum.Enum):
    """How much of today's restarts the logs can show."""

    NONE = enum.auto()
    PARTIAL = enum.auto()
    WHOLE = enum.auto()


def coverage(newest: float, day_start: float, *, missed: bool) -> Coverage:
    """Judge what a pass over the logs can show about today.

    Without a log written today there is nothing to count from, however long
    the daemon has run: a missing, empty or silent directory shows nothing.

    Parameters
    ----------
    newest : float
        When the newest log read was last written, or negative infinity.
    day_start : float
        Local midnight, from which the restarts are counted.
    missed : bool
        Whether a log could not be read or a cap stopped the pass.

    Returns
    -------
    Coverage
        ``NONE`` without a log for today, ``PARTIAL`` when restarts may be
        missing, and otherwise ``WHOLE``.

    Examples
    --------
    >>> coverage(10.0, day_start=0.0, missed=True).name
    'PARTIAL'
    """
    if newest < day_start:
        return Coverage.NONE
    return Coverage.PARTIAL if missed else Coverage.WHOLE


@dataclasses.dataclass(frozen=True, slots=True)
class Shown:
    """What a pass over the logs allows to be said of the day's restarts.

    ``listed`` is ``None`` when nothing can be said. ``is_partial`` marks a list
    that may be missing some, and ``complete`` holds the restarts only when
    none can be missing.
    """

    listed: tuple[Restart, ...] | None
    is_partial: bool = False
    complete: tuple[Restart, ...] | None = None


def shown(seen: Coverage, restarts: cabc.Sequence[Restart]) -> Shown:
    """Say which restarts may be listed, and how far they can be trusted.

    Parameters
    ----------
    seen : Coverage
        How much of the day the logs show.
    restarts : collections.abc.Sequence[Restart]
        The restarts found in them.

    Returns
    -------
    Shown
        Nothing without a log for today, a lower bound from a partial pass, and
        the whole list from a whole one.

    Examples
    --------
    >>> shown(Coverage.NONE, []).listed is None
    True
    """
    if seen is Coverage.NONE:
        return Shown(None)
    listed = tuple(restarts)
    if seen is Coverage.PARTIAL:
        return Shown(listed, is_partial=True)
    return Shown(listed, complete=listed)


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
