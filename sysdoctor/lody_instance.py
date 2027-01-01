"""Observe the Lody daemon and its worker for the ``Lody instance`` row.

``observe`` gathers one bounded observation: the daemon's and worker's start
times from procfs, today's restarts from Lody's logs, and OOM kills from the
unit's journal and cgroup counter. The present time and where to read are
passed in as ``Sources``. ``lody_report`` presents the result.
"""

import dataclasses
import time
from pathlib import Path

import sysdoctor.activity as activity_api
import sysdoctor.lody_journal as journal_api
import sysdoctor.lody_kills as kills_api
import sysdoctor.lody_log_lines as lines_api
import sysdoctor.lody_restart_scan as scan_api
import sysdoctor.lody_restarts as restarts_api
import sysdoctor.lody_worker as worker_api
import sysdoctor.procfs as procfs_api
import sysdoctor.units as unit_api

# How long before midnight a planned restart may have been announced.
ANNOUNCE_SECONDS = 3600.0


@dataclasses.dataclass(frozen=True, slots=True)
class Sources:
    """The present time, and where one observation reads from.

    ``now`` is the caller's reading of the clock. ``proc_root`` holds the
    process tree, ``ticks`` is its clock ticks in a second, ``logs`` is Lody's
    log directory and ``journal`` runs one journal command.
    """

    now: float
    proc_root: Path = Path("/proc")
    logs: Path = dataclasses.field(default_factory=scan_api.log_directory)
    journal: journal_api.JournalReader = activity_api.journal_output
    ticks: int = worker_api.CLOCK_TICKS


@dataclasses.dataclass(frozen=True, slots=True)
class Instance:
    """One observation of the daemon, its worker and today's restarts.

    ``worker`` is ``None`` when no worker process was named; ``problem`` then
    says why. ``restarts`` is ``None`` when the logs could not be read, and
    ``is_partial`` marks a scan that may have missed some. ``journal_gap`` says
    why the OOM journal's evidence is not whole. ``is_first_worker`` is set when
    the worker is shown to be the one that the daemon launched.
    """

    started_text: str
    daemon_started: float | None = None
    worker: int | None = None
    worker_started: float | None = None
    problem: str = "worker not running"
    restarts: tuple[restarts_api.Restart, ...] | None = ()
    is_partial: bool = False
    journal_gap: kills_api.JournalGap = kills_api.JournalGap.NONE
    is_first_worker: bool = False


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


def _midnight(now: float) -> float:
    """Return the start of the local day holding ``now``.

    Returns
    -------
    float
        Epoch seconds of local midnight.
    """
    day = time.localtime(now)
    return time.mktime((day.tm_year, day.tm_mon, day.tm_mday, 0, 0, 0, 0, 0, -1))


def _with_restarts(
    instance: Instance,
    timeout: float,
    rose_during: tuple[float, float] | None,
    sources: Sources,
) -> Instance:
    """Add today's restarts and their causes to an observation.

    Returns
    -------
    Instance
        The observation, with ``restarts`` set to ``None`` when the logs cannot
        tell.
    """
    since = _midnight(sources.now)
    logs = scan_api.restart_lines(since - ANNOUNCE_SECONDS, sources.logs)
    seen = restarts_api.coverage(
        logs.newest, since, missed=bool(logs.failed or logs.truncated)
    )
    if seen is restarts_api.Coverage.NONE:
        return dataclasses.replace(instance, restarts=None)
    found = restarts_api.find_restarts(
        lines_api.read_events(logs.text), since, instance.daemon_started
    )
    kills, gap = (
        journal_api.kills(timeout, sources.journal)
        if found
        else ([], kills_api.JournalGap.NONE)
    )
    restarts = tuple(
        restarts_api.attribute(
            found, restarts_api.OomEvidence(tuple(kills), rose_during)
        )
    )
    is_whole = seen is restarts_api.Coverage.WHOLE
    return dataclasses.replace(
        instance,
        restarts=restarts,
        is_partial=not is_whole,
        journal_gap=gap,
        is_first_worker=restarts_api.started_with_daemon(
            instance.daemon_started,
            instance.worker_started,
            restarts if is_whole else None,
            since,
        ),
    )


def _unit_start(text: str) -> float | None:
    """Read the unit's start, which systemd prints in the local zone.

    Returns
    -------
    float | None
        Epoch seconds, or ``None`` when the unit reports no start.
    """
    parts = text.split()
    try:
        _, day, clock, zone = parts
        moment = time.strptime(f"{day} {clock}", "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    # The zone's name settles the hour that a clock change repeats.
    # Standard time wins where a zone has one name for both.
    summer = {time.tzname[1]: 1, time.tzname[0]: 0}.get(zone, -1)
    return time.mktime((*moment[:8], summer))


def _with_processes(instance: Instance, main_pid: str, sources: Sources) -> Instance:
    """Add the worker's process facts to an observation.

    Returns
    -------
    Instance
        The observation with the worker and its start, or why none is named.
    """
    worker = worker_api.resolve_worker(main_pid, sources.proc_root)
    if worker.pid is None:
        problem = (
            "worker not running" if worker.missing else f"worker unknown: {worker.note}"
        )
        return dataclasses.replace(instance, problem=problem)
    return dataclasses.replace(
        instance,
        worker=int(worker.pid),
        worker_started=worker_api.start_time(
            worker.pid, sources.proc_root, sources.ticks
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
    unit: dict[str, str],
    timeout: float,
    sources: Sources,
    rose_during: tuple[float, float] | None = None,
) -> Instance:
    """Gather one observation of the Lody daemon and its worker.

    Parameters
    ----------
    unit : dict[str, str]
        The Lody service properties.
    timeout : float
        Journal probe budget in seconds.
    sources : Sources
        The present time, and where to read from.
    rose_during : tuple[float, float] | None
        Start and end of the sample window when the cgroup's ``oom_kill``
        counter rose during it.

    Returns
    -------
    Instance
        The observation. An inactive unit has no worker.

    Examples
    --------
    ``observe({"ActiveState": "failed"}, 3, Sources(time.time())).problem`` is
    ``"worker not running"``.
    """
    started = unit.get("ExecMainStartTimestamp") or ""
    instance = Instance(started or "unknown", daemon_started=_unit_start(started))
    if not unit.get("ActiveState"):
        problem = "worker unknown: the unit could not be queried"
        instance = dataclasses.replace(instance, problem=problem)
    pid = unit.get("MainPID", "")
    if _is_running(unit.get("ActiveState"), pid):
        instance = _with_processes(instance, pid, sources)
    return _with_restarts(instance, timeout, rose_during, sources)
