"""The events that Lody's restarts are counted from, each dated in epoch seconds.

``lody_log_lines`` makes them from log lines and ``lody_restarts`` reads them.
This module is pure: it holds types only and imports nothing from
``sysdoctor``.
"""

import dataclasses
import enum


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
    announced, in seconds, when it gave one.
    """

    at: float
    cause: ExitCause
    delay: int | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class FatalPublished:
    """The runner stopped replacing its worker, at the exit that tripped a limit.

    It writes this in place of that exit's retry, and may write it again while
    it stays stopped.
    """

    at: float
    cause: ExitCause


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
    | FatalPublished
    | RestartRequested
)
