"""The events that Lody's restarts are counted from, each dated in epoch seconds.

``lody_log_lines`` makes them from log lines and ``lody_restarts`` reads them.
This module is pure: it holds types only and imports nothing from
``sysdoctor``.
"""

import dataclasses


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
    cause: str
    repeat_key: str = ""


type Event = (
    RunnerStarted | WorkerSpawned | WorkerStarted | HeapRestartAnnounced | WorkerExited
)
