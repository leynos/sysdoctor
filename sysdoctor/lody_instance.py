"""Observe the Lody daemon and its worker for the ``Lody instance`` row.

``observe`` gathers one bounded observation: the daemon's and worker's start
times from procfs, today's restarts from Lody's logs, and OOM kills from the
unit's journal and cgroup counter. Where to read is passed in as ``Sources``
and the time as a ``Moment``. ``lody_report`` words the result.
"""

import dataclasses
import enum
import functools
import time
import typing as typ
from pathlib import Path

import sysdoctor.activity as activity_api
import sysdoctor.journal as records_api
import sysdoctor.lody_journal as journal_api
import sysdoctor.lody_kills as kills_api
import sysdoctor.lody_log_lines as lines_api
import sysdoctor.lody_oom as oom_api
import sysdoctor.lody_restart_files as files_api
import sysdoctor.lody_restart_scan as scan_api
import sysdoctor.lody_restarts as restarts_api
import sysdoctor.lody_worker as worker_api
import sysdoctor.procfs as procfs_api
import sysdoctor.units as unit_api

if typ.TYPE_CHECKING:
    import collections.abc as cabc


class Problem(enum.Enum):
    """Why there is no worker to name, when procfs has nothing to add."""

    NOT_RUNNING = enum.auto()
    UNIT_UNQUERIED = enum.auto()


type WorkerProblem = Problem | worker_api.Reason


def oom_kills(unit: dict[str, str]) -> int | None:
    """Read the unit cgroup's cumulative ``oom_kill`` counter.

    Parameters
    ----------
    unit : dict[str, str]
        Unit properties carrying ``ControlGroup``.

    Returns
    -------
    int | None
        The counter, or ``None`` when the cgroup cannot be read.
    """
    path = unit_api.cgroup(unit)
    if path is None:
        return None
    return procfs_api.fields(procfs_api.read(path / "memory.events")).get("oom_kill")


def local_midnight(now: float) -> float:
    """Return the start of the local day holding ``now``.

    Parameters
    ----------
    now : float
        Epoch seconds.

    Returns
    -------
    float
        Epoch seconds of local midnight.
    """
    day = time.localtime(now)
    return time.mktime((day.tm_year, day.tm_mon, day.tm_mday, 0, 0, 0, 0, 0, -1))


@dataclasses.dataclass(frozen=True, slots=True)
class Processes:
    """The process tree: ``root`` holds it, ``ticks`` is its ticks a second."""

    root: Path = Path("/proc")
    ticks: int = dataclasses.field(default_factory=worker_api.clock_ticks)


@dataclasses.dataclass(frozen=True, slots=True)
class Logs:
    """Lody's logs: where they are, and the clocks a pass over them needs.

    ``monotonic`` times the scan's cap and ``day_start`` gives the local
    midnight before a moment.
    """

    directory: Path = dataclasses.field(default_factory=files_api.log_directory)
    monotonic: cabc.Callable[[], float] = time.monotonic
    day_start: cabc.Callable[[float], float] = local_midnight


@dataclasses.dataclass(frozen=True, slots=True)
class Counter:
    """The unit cgroup's ``oom_kill`` counter, and the time of a reading."""

    clock: cabc.Callable[[], float] = time.time
    oom_kills: cabc.Callable[[dict[str, str]], int | None] = oom_kills


@dataclasses.dataclass(frozen=True, slots=True)
class Sources:
    """The ports that observing reads this host through.

    ``journal`` runs one journal command.
    """

    processes: Processes = dataclasses.field(default_factory=Processes)
    logs: Logs = dataclasses.field(default_factory=Logs)
    journal: records_api.JournalReader = activity_api.journal_output
    counter: Counter = dataclasses.field(default_factory=Counter)


@dataclasses.dataclass(frozen=True, slots=True)
class CounterReading:
    """One reading of the unit cgroup's ``oom_kill`` counter, and its time."""

    at: float
    count: int | None


def rose_during(
    first: CounterReading, last: CounterReading
) -> tuple[float, float] | None:
    """Give the window between two readings when the counter rose in it.

    Parameters
    ----------
    first : CounterReading
        The reading that opens the sample window.
    last : CounterReading
        The reading that closes it.

    Returns
    -------
    tuple[float, float] | None
        The window's start and end, or ``None`` when either reading failed or
        the counter did not rise.

    Examples
    --------
    >>> rose_during(CounterReading(1.0, 0), CounterReading(2.0, 1))
    (1.0, 2.0)
    """
    if first.count is None or last.count is None:
        return None
    return (first.at, last.at) if last.count > first.count else None


@dataclasses.dataclass(frozen=True, slots=True)
class Moment:
    """When an observation is made.

    ``rose_during`` is the start and end of the sample window when the
    cgroup's ``oom_kill`` counter rose during it.
    """

    now: float
    rose_during: tuple[float, float] | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class Instance:
    """One observation of the daemon, its worker and today's restarts.

    ``unit_started`` is the daemon's start as the unit prints it, empty when it
    reports none. ``worker`` is ``None`` when no worker process was named;
    ``problem`` then says why. ``restarts`` is ``None`` when the logs could not
    be read, and ``is_partial`` marks a scan that may have missed some.
    ``journal_gap`` says why the OOM journal's evidence is not whole.
    ``is_first_worker`` is set when the evidence points to the worker that the
    daemon launched.
    """

    unit_started: str = ""
    daemon_started: float | None = None
    worker: int | None = None
    worker_started: float | None = None
    problem: WorkerProblem = Problem.NOT_RUNNING
    restarts: tuple[restarts_api.Restart, ...] | None = ()
    is_partial: bool = False
    journal_gap: kills_api.JournalGap = kills_api.JournalGap.NONE
    is_first_worker: bool = False


type KillReader = cabc.Callable[[], tuple[list[float], kills_api.JournalGap]]


def _with_restarts(
    instance: Instance, logs: Logs, read_kills: KillReader, moment: Moment
) -> Instance:
    """Add today's restarts and their causes to an observation.

    Returns
    -------
    Instance
        The observation, with ``restarts`` set to ``None`` when the logs cannot
        tell.
    """
    since = logs.day_start(moment.now)
    lines = scan_api.restart_lines(
        restarts_api.read_from(since), logs.directory, logs.monotonic
    )
    seen = restarts_api.coverage(
        lines.newest, since, missed=bool(lines.failed or lines.truncated)
    )
    # Without a log for today, older ones say nothing that may be shown.
    events = (
        [] if seen is restarts_api.Coverage.NONE else lines_api.read_events(lines.text)
    )
    found = restarts_api.find_restarts(
        events,
        since,
        instance.daemon_started,
        is_partial=seen is restarts_api.Coverage.PARTIAL,
    )
    kills, gap = read_kills() if found else ([], kills_api.JournalGap.NONE)
    evidence = oom_api.OomEvidence(tuple(kills), moment.rose_during)
    shown = restarts_api.shown(seen, oom_api.attribute(found, evidence))
    return dataclasses.replace(
        instance,
        restarts=shown.listed,
        is_partial=shown.is_partial,
        journal_gap=gap,
        is_first_worker=restarts_api.infers_first_worker(
            instance.daemon_started, instance.worker_started, shown.complete, since
        ),
    )


def _with_processes(
    instance: Instance, main_pid: str, processes: Processes
) -> Instance:
    """Add the worker's process facts to an observation.

    Returns
    -------
    Instance
        The observation with the worker and its start, or why none is named.
    """
    worker = worker_api.resolve_worker(main_pid, processes.root)
    if worker.pid is None:
        reason = None if worker.missing else worker.reason
        problem = reason or Problem.NOT_RUNNING
        return dataclasses.replace(instance, problem=problem)
    return dataclasses.replace(
        instance,
        worker=int(worker.pid),
        worker_started=worker_api.start_time(
            worker.pid, processes.root, processes.ticks
        ),
    )


def _is_running(state: str | None, pid: str) -> bool:
    """Report whether the unit has a live main process to look up.

    Returns
    -------
    bool
        Whether the unit is active with a non-zero process identifier.
    """
    has_pid = pid.isdigit() and pid != "0"
    return state == "active" and has_pid


def observe(
    unit: dict[str, str], timeout: float, sources: Sources, moment: Moment
) -> Instance:
    """Gather one observation of the Lody daemon and its worker.

    Parameters
    ----------
    unit : dict[str, str]
        The Lody service properties.
    timeout : float
        Journal probe budget in seconds.
    sources : Sources
        Where to read from.
    moment : Moment
        The present time, and any rise of the OOM counter just seen.

    Returns
    -------
    Instance
        The observation. An inactive unit has no worker.

    Examples
    --------
    ``observe({"ActiveState": "failed"}, 3, Sources(), Moment(now)).problem``
    is ``Problem.NOT_RUNNING``.
    """
    started = unit.get("ExecMainStartTimestamp") or ""
    instance = Instance(started, daemon_started=unit_api.timestamp(started))
    if not unit.get("ActiveState"):
        instance = dataclasses.replace(instance, problem=Problem.UNIT_UNQUERIED)
    pid = unit.get("MainPID", "")
    if _is_running(unit.get("ActiveState"), pid):
        instance = _with_processes(instance, pid, sources.processes)
    read_kills = functools.partial(journal_api.kills, timeout, sources.journal)
    return _with_restarts(instance, sources.logs, read_kills, moment)
