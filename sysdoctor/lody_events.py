"""The events that Lody's restarts are counted from, each dated in epoch seconds.

``lody_log_lines`` makes them from log lines and ``lody_restarts`` reads them.
This module is pure: it holds types, and what a dated report alone can say,
and imports nothing from ``sysdoctor``.
"""

import dataclasses
import enum
import math

# The longest wait before a retry in Lody 0.122.0: ``DEFAULT_MAX_RETRY_MS`` in
# ``daemon-runner``, which its supervisor does not override.
MAX_RETRY_SECONDS = 60
# What a repeat may add to the announced wait: ``scheduleRetry`` prints the wait
# rounded to the second, and the lines take a moment to be written.
REPEAT_SLACK_SECONDS = 1.0


class Cause(enum.Enum):
    """Why a worker was replaced, when there is no status to say it."""

    OOM_KILL = enum.auto()
    HEAP_BUDGET = enum.auto()
    OOM_DURING_HEAP = enum.auto()
    REMOTE_RESTART = enum.auto()
    V8_EXHAUSTED = enum.auto()
    UNKNOWN = enum.auto()
    # The worker was ended by a signal, which the runner does not name.
    SIGNAL = enum.auto()


@dataclasses.dataclass(frozen=True, slots=True)
class ExitStatus:
    """A crashed worker's exit status."""

    status: int


@dataclasses.dataclass(frozen=True, slots=True)
class UnrecognizedExit:
    """An end that the runner words in a way this package does not know."""

    word: str


type ExitCause = Cause | ExitStatus | UnrecognizedExit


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
class RetryPublished:
    """The runner published that it is waiting to replace a worker that went.

    It may publish one waiting retry several times. ``delay`` is the wait it
    announced, in seconds, when it gave one. ``is_repeat`` marks a phase that
    only a repeat can have: ``offline`` or ``starting``.
    """

    at: float
    cause: ExitCause
    delay: int | None = None
    is_repeat: bool = False

    def earliest_original(self) -> float:
        """Say how long ago this crash may first have been published.

        A first publication is ``reconnecting``, because the retry timer is
        then pending. So is a repeat made while it still pends, which is
        therefore no older than the wait. Once it has fired the phase is
        ``offline`` or ``starting``, and nothing bounds the repeat's age.

        Returns
        -------
        float
            Epoch seconds, or negative infinity for a phase only a repeat has.

        Examples
        --------
        >>> RetryPublished(100.0, Cause.SIGNAL, delay=4).earliest_original()
        95.0
        """
        if self.is_repeat:
            return -math.inf
        wait = MAX_RETRY_SECONDS if self.delay is None else self.delay
        return self.at - wait - REPEAT_SLACK_SECONDS


@dataclasses.dataclass(frozen=True, slots=True)
class RestartRequested:
    """A worker asked the runner to replace it."""

    at: float


type Event = (
    RunnerStarted
    | WorkerSpawned
    | WorkerStarted
    | HeapRestartAnnounced
    | RetryPublished
    | RestartRequested
)


def earliest_exit(event: Event) -> float:
    """Say how early the exit that this line reports may have happened.

    Parameters
    ----------
    event : Event
        One log line's event.

    Returns
    -------
    float
        Epoch seconds, or negative infinity when the line does not say.

    Examples
    --------
    >>> earliest_exit(RestartRequested(100.0))
    100.0
    >>> earliest_exit(WorkerStarted(100.0))
    -inf
    """
    match event:
        case RestartRequested(at):
            return at
        case RetryPublished():
            return event.earliest_original()
    return -math.inf
