"""Report the Lody daemon and its worker for the ``Lody instance`` row.

``observe`` gathers one bounded observation: the daemon's and worker's start
times from procfs, today's restarts from Lody's logs, and OOM kills from the
unit's journal and cgroup counter. ``render`` and ``as_json`` present it
without probing again.
"""

import dataclasses
import datetime as dt
import time
import typing as typ
from pathlib import Path

import sysdoctor.lody_journal as journal_api
import sysdoctor.lody_restart_scan as scan_api
import sysdoctor.lody_restarts as restarts_api
import sysdoctor.lody_worker as worker_api
import sysdoctor.procfs as procfs_api
import sysdoctor.units as unit_api

# How long before midnight a planned restart may have been announced.
ANNOUNCE_SECONDS = 3600.0
# Restarts whose times the row lists; the count covers the whole day.
LISTED_RESTARTS = 3
STAMP_FORMAT = "%a %Y-%m-%d %H:%M:%S %Z"


@dataclasses.dataclass(frozen=True, slots=True)
class Instance:
    """One observation of the daemon, its worker and today's restarts.

    ``worker`` is ``None`` when no worker process was named; ``problem`` then
    says why. ``restarts`` is ``None`` when the logs could not be read, and
    ``is_partial`` marks a scan that may have missed some. ``journal_gap`` says
    why the OOM journal's evidence is not whole.
    """

    started_text: str
    daemon_started: float | None = None
    worker: int | None = None
    worker_started: float | None = None
    problem: str = "worker not running"
    restarts: tuple[restarts_api.Restart, ...] | None = ()
    is_partial: bool = False
    journal_gap: str = ""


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
    instance: Instance, timeout: float, rose_during: tuple[float, float] | None
) -> Instance:
    """Add today's restarts and their causes to an observation.

    A missing log directory shows nothing. A directory with no recent log
    shows that nothing restarted only for a daemon that started before today:
    one that started today would have written its launch there.

    Returns
    -------
    Instance
        The observation, with ``restarts`` set to ``None`` when the logs cannot
        tell.
    """
    since = _midnight(time.time())
    logs = scan_api.restart_lines(since - ANNOUNCE_SECONDS)
    launched = instance.daemon_started
    is_older = launched is not None and launched < since
    is_quiet_proof = is_older and not logs.failed
    if not (logs.read or is_quiet_proof):
        return dataclasses.replace(instance, restarts=None)
    found = restarts_api.parse_restarts(logs.text, since, launched)
    kills, gap = journal_api.kills(timeout) if found else ([], "")
    evidence = restarts_api.OomEvidence(tuple(kills), rose_during)
    return dataclasses.replace(
        instance,
        restarts=tuple(restarts_api.attribute(found, evidence)),
        is_partial=bool(logs.failed or logs.truncated),
        journal_gap=gap,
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


def _with_processes(instance: Instance, main_pid: str, proc_root: Path) -> Instance:
    """Add the worker's process facts to an observation.

    Returns
    -------
    Instance
        The observation with the worker and its start, or why none is named.
    """
    worker = worker_api.resolve_worker(main_pid, proc_root)
    if worker.pid is None:
        problem = (
            "worker not running" if worker.missing else f"worker unknown: {worker.note}"
        )
        return dataclasses.replace(instance, problem=problem)
    return dataclasses.replace(
        instance,
        worker=int(worker.pid),
        worker_started=worker_api.start_time(worker.pid, proc_root),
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
    rose_during: tuple[float, float] | None = None,
    proc_root: Path = Path("/proc"),
) -> Instance:
    """Gather one observation of the Lody daemon and its worker.

    Parameters
    ----------
    unit : dict[str, str]
        The Lody service properties.
    timeout : float
        Journal probe budget in seconds.
    rose_during : tuple[float, float] | None
        Start and end of the sample window when the cgroup's ``oom_kill``
        counter rose during it.
    proc_root : Path
        Directory holding the process tree, injectable for tests.

    Returns
    -------
    Instance
        The observation. An inactive unit has no worker.

    Examples
    --------
    ``observe({"ActiveState": "failed"}, 3).problem`` is
    ``"worker not running"``.
    """
    started = unit.get("ExecMainStartTimestamp") or ""
    instance = Instance(started or "unknown", daemon_started=_unit_start(started))
    if not unit.get("ActiveState"):
        problem = "worker unknown: the unit could not be queried"
        instance = dataclasses.replace(instance, problem=problem)
    pid = unit.get("MainPID", "")
    if _is_running(unit.get("ActiveState"), pid):
        instance = _with_processes(instance, pid, proc_root)
    return _with_restarts(instance, timeout, rose_during)


def _moment(stamp: float) -> dt.datetime:
    """Express epoch seconds in local time.

    Returns
    -------
    datetime.datetime
        The aware local time.
    """
    return dt.datetime.fromtimestamp(stamp, dt.UTC).astimezone()


def _is_the_first(instance: Instance, started: float, daemon: float | None) -> bool:
    """Report whether this is still the worker that the daemon launched.

    Only a whole scan that covers the daemon's life can show it: one that
    began before today, or restarts since, leave it unshown.

    Returns
    -------
    bool
        Whether the worker started with the daemon and was not replaced.
    """
    if daemon is None or instance.restarts is None:
        return False
    if instance.is_partial:
        return False
    if started - daemon > restarts_api.LAUNCH_SECONDS or daemon < _midnight(
        time.time()
    ):
        return False
    return not any(restart.at >= daemon for restart in instance.restarts)


def _worker_text(instance: Instance) -> str:
    """Say when the worker started, or why none is named.

    Returns
    -------
    str
        The worker phrase of the row.
    """
    if instance.worker is None:
        return instance.problem
    started, daemon = instance.worker_started, instance.daemon_started
    if started is None:
        return "worker start time unavailable"
    if _is_the_first(instance, started, daemon):
        return "worker started with the daemon"
    return f"worker started {_moment(started).strftime(STAMP_FORMAT)}"


def _restarts_text(instance: Instance) -> str:
    """Count today's restarts and list the latest ones with their causes.

    Returns
    -------
    str
        A parenthesized note led by a space.
    """
    restarts = instance.restarts
    if restarts is None:
        return " (restarts today unavailable: Lody logs could not be read)"
    if not restarts:
        if instance.is_partial:
            return " (no restart seen today; Lody logs only partly read)"
        return " (0 restarts today)"
    count = f"{'at least ' if instance.is_partial else ''}{len(restarts)}"
    noun = "restart" if len(restarts) == 1 else "restarts"
    listed = ", ".join(
        f"{_moment(restart.at):%H:%M} {restart.cause}"
        for restart in restarts[-LISTED_RESTARTS:]
    )
    gap = f"; OOM journal {instance.journal_gap}" if instance.journal_gap else ""
    return f" ({count} {noun} today: {listed}{gap})"


def render(instance: Instance) -> str:
    """Render the ``Lody instance`` row.

    Parameters
    ----------
    instance : Instance
        The observation to present.

    Returns
    -------
    str
        The daemon and worker starts, today's restarts and the counter note.

    Examples
    --------
    >>> render(Instance("unknown")).split("; ")[:2]
    ['daemon started unknown', 'worker not running']
    """
    return (
        f"daemon started {instance.started_text}; "
        f"{_worker_text(instance)}{_restarts_text(instance)}; "
        "limit events are cumulative for the current cgroup, not rates"
    )


def _iso(stamp: float | None) -> str | None:
    """Render an optional time for JSON.

    Returns
    -------
    str | None
        Local ISO 8601 with a UTC offset, or ``None``.
    """
    return None if stamp is None else _moment(stamp).isoformat(timespec="seconds")


def as_json(instance: Instance) -> dict[str, typ.Any]:
    """Present the observation as the ``lody`` object of ``--json``.

    Parameters
    ----------
    instance : Instance
        The observation to present.

    Returns
    -------
    dict[str, typing.Any]
        ``daemon_started``, ``oom_journal_gap`` and ``worker``; unobserved
        values are ``None``, so a failed read is never an empty restart list.
        The gap is ``None`` when the journal's evidence was whole or not needed.

    Examples
    --------
    >>> as_json(Instance("unknown"))["worker"]["restarts"]
    []
    """
    restarts = instance.restarts
    return {
        "daemon_started": _iso(instance.daemon_started),
        "oom_journal_gap": instance.journal_gap or None,
        "worker": {
            "pid": instance.worker,
            "started": _iso(instance.worker_started),
            "restarts": None
            if restarts is None
            else [{"at": _iso(item.at), "cause": item.cause} for item in restarts],
            "restarts_complete": restarts is not None and not instance.is_partial,
        },
    }
