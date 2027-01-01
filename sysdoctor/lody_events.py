"""The events that Lody's restarts are counted from, each dated in epoch seconds.

``lody_log_lines`` makes them from log lines and ``lody_restarts`` reads them.
This module is pure: it holds types only and imports nothing from
``sysdoctor``.
"""

import dataclasses
import enum


class Cause(enum.Enum):
    """Why a worker was replaced, when no exit status says it."""

    OOM_KILL = enum.auto()
    HEAP_BUDGET = enum.auto()
    OOM_DURING_HEAP = enum.auto()
    REMOTE_RESTART = enum.auto()
    V8_EXHAUSTED = enum.auto()
    UNKNOWN = enum.auto()


@dataclasses.dataclass(frozen=True, slots=True)
class ExitCode:
    """How the runner says a crashed worker ended.

    ``value`` is an exit status in digits, or the word that the runner gives in
    place of one, such as ``signal``.
    """

    value: str


type ExitCause = Cause | ExitCode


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

    ``repeat_key`` is an opaque key, the same each time the runner reports this
    exit again, that ``lody_restarts`` only compares. It is empty for an exit
    that is reported once.
    """

    at: float
    cause: ExitCause
    repeat_key: str = ""


type Event = (
    RunnerStarted | WorkerSpawned | WorkerStarted | HeapRestartAnnounced | WorkerExited
)
