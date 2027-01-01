"""Report the Lody daemon and its worker for the ``Lody instance`` row.

``observe`` gathers one bounded observation: the daemon's and worker's start
times from procfs, today's restarts from Lody's logs, and OOM kills from the
unit's journal and cgroup counter. ``render`` and ``as_json`` present it
without probing again.
"""

import dataclasses
import datetime as dt
import json
import math
import time
import typing as typ
from pathlib import Path

import sysdoctor.activity as activity_api
import sysdoctor.command as command_api
import sysdoctor.command_journals as journals_api
import sysdoctor.lody_restart_scan as scan_api
import sysdoctor.lody_restarts as restarts_api
import sysdoctor.lody_worker as worker_api
import sysdoctor.procfs as procfs_api
import sysdoctor.units as unit_api

# A worker this close to the daemon's own start was launched with it.
LAUNCH_SECONDS = 60.0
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


def _journal_record(line: str) -> tuple[float, str, str] | None:
    """Read one JSON journal record's time, message and unit.

    Returns
    -------
    tuple[float, str, str] | None
        Epoch seconds, message and unit, or ``None`` for an unusable record.
    """
    try:
        record = json.loads(line)
        stamp = int(record["__REALTIME_TIMESTAMP"]) / 1e6
        message = record["MESSAGE"]
        unit = record.get("USER_UNIT", "")
    except ValueError, KeyError, TypeError:
        return None
    return (stamp, message, unit) if isinstance(message, str) else None


def _reload_doubt(timeout: float) -> str:
    """Ask whether any line from the reload function exists since boot.

    Returns
    -------
    str
        ``""`` when one does, so a day without reload lines was only a day
        without reloads; otherwise why that cannot be told.
    """
    output = activity_api.journal_output(command_api.LODY_RELOAD_CHECK, timeout)
    if output is None:
        return "cannot tell: reload check failed"
    if any(_journal_record(line) for line in output.splitlines()):
        return ""
    return "cannot tell: no reload record"


def _journal_kills(timeout: float) -> tuple[list[float], str]:
    """Read when the service manager noted OOM kills in the unit.

    Returns
    -------
    tuple[list[float], str]
        Kill times, and the journal's gap: ``""``, ``unavailable`` when the
        probe failed, ``cannot tell: ...`` when notices repeat and nothing
        shows that reload lines can be read, or ``incomplete`` when
        it returned as many records as it may, so older ones may be missing.
    """
    output = activity_api.journal_output(command_api.LODY_OOM_JOURNAL, timeout)
    if output is None:
        return [], "unavailable"
    lines = output.splitlines()
    records = [record for line in lines if (record := _journal_record(line))]
    is_full = len(lines) >= journals_api.LODY_OOM_RECORDS
    notices = [
        stamp
        for stamp, message, unit in records
        if unit == command_api.UNITS[0] and "killed by the OOM killer" in message
    ]
    # Every other record comes from the function that logs reloads, which is
    # matched by an internal name. With none, repeated notices may be repeats.
    is_blind = not any(message.startswith("Reloading") for _, message, _ in records)
    doubt = _reload_doubt(timeout) if is_blind and len(notices) > 1 else ""
    if doubt:
        return [], doubt
    finished = [
        stamp
        for stamp, message, _ in records
        if message.startswith("Reloading finished")
    ]
    oldest = min((stamp for stamp, _, _ in records), default=-math.inf)
    kills = restarts_api.genuine_kills(
        notices, finished, oldest if is_full else -math.inf
    )
    return kills, "incomplete" if is_full else ""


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

    Returns
    -------
    Instance
        The observation, with ``restarts`` set to ``None`` when no log could
        be read.
    """
    since = _midnight(time.time())
    logs = scan_api.restart_lines(since - ANNOUNCE_SECONDS)
    if logs.failed and not logs.read:
        return dataclasses.replace(instance, restarts=None)
    found = restarts_api.parse_restarts(logs.text, since)
    kills, gap = _journal_kills(timeout) if found else ([], "")
    evidence = restarts_api.OomEvidence(tuple(kills), rose_during)
    return dataclasses.replace(
        instance,
        restarts=tuple(restarts_api.attribute(found, evidence)),
        is_partial=bool(logs.failed or logs.truncated),
        journal_gap=gap,
    )


def _with_processes(instance: Instance, main_pid: str, proc_root: Path) -> Instance:
    """Add the daemon's and worker's process facts to an observation.

    Returns
    -------
    Instance
        The observation with start times, and the worker or why none is named.
    """
    daemon = worker_api.start_time(main_pid, proc_root)
    worker = worker_api.resolve_worker(main_pid, proc_root)
    if worker.pid is None:
        problem = (
            "worker not running" if worker.missing else f"worker unknown: {worker.note}"
        )
        return dataclasses.replace(instance, daemon_started=daemon, problem=problem)
    return dataclasses.replace(
        instance,
        daemon_started=daemon,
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
    instance = Instance(unit.get("ExecMainStartTimestamp") or "unknown")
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
    if daemon is not None and started - daemon <= LAUNCH_SECONDS:
        return "worker started with the daemon"
    return f"worker started {_moment(started).strftime(STAMP_FORMAT)}"


def _restarts_text(instance: Instance) -> str:
    """Count today's restarts and list the latest ones with their causes.

    Returns
    -------
    str
        A parenthesized note led by a space, or an empty string when a complete
        scan found no restart.
    """
    restarts = instance.restarts
    if restarts is None:
        return " (restarts today unavailable: Lody logs could not be read)"
    if not restarts:
        partial = " (no restart seen today; Lody logs only partly read)"
        return partial if instance.is_partial else ""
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
        ``daemon_started`` and ``worker``; unobserved values are ``None``, so a
        failed read is never an empty restart list.

    Examples
    --------
    >>> as_json(Instance("unknown"))["worker"]["restarts"]
    []
    """
    restarts = instance.restarts
    return {
        "daemon_started": _iso(instance.daemon_started),
        "worker": {
            "pid": instance.worker,
            "started": _iso(instance.worker_started),
            "restarts": None
            if restarts is None
            else [{"at": _iso(item.at), "cause": item.cause} for item in restarts],
            "restarts_complete": restarts is not None and not instance.is_partial,
        },
    }
