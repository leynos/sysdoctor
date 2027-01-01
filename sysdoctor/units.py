"""Render systemd unit observations for the ``sysdoctor`` dashboard.

The module turns unit properties and cgroup counters into assessment strings.
It reads procfs and cgroup files only; the manager probes live in
``sysdoctor.host``.
"""

import time
from pathlib import Path

import sysdoctor.procfs as procfs_api

GIB = 1024**3


def gib(value: str | int | None) -> str:
    """Format memory values while preserving unavailable/unlimited states.

    Parameters
    ----------
    value : str | int | None
        Raw byte count, ``infinity``, or a missing value.

    Returns
    -------
    str
        A gibibyte figure, ``unlimited``, or ``unknown``.
    """
    text = str(value)
    if text.isdigit():
        return f"{int(text) / GIB:.1f} GiB"
    return "unlimited" if text == "infinity" else "unknown"


def timestamp(text: str) -> float | None:
    """Read a unit timestamp, which systemd prints in the local zone.

    It depends on the host's time zone on purpose: systemd prints local time,
    so the host's zone is the only one that reads the text back. The day's
    start is injected into ``lody_instance`` because it decides which restarts
    count, and a test must place that boundary. This is a fixed reading of
    given text, which no caller would do any other way.

    Parameters
    ----------
    text : str
        A property such as ``ExecMainStartTimestamp``.

    Returns
    -------
    float | None
        Epoch seconds, or ``None`` when the property holds no time.

    Examples
    --------
    >>> timestamp("") is None
    True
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


def cgroup(unit: dict[str, str]) -> Path | None:
    """Locate a current service cgroup; never fall back to the root cgroup.

    Parameters
    ----------
    unit : dict[str, str]
        Unit properties carrying ``ControlGroup``.

    Returns
    -------
    Path | None
        The unit's cgroup directory, or ``None`` when it has none.
    """
    name = unit.get("ControlGroup")
    return Path("/sys/fs/cgroup") / name.lstrip("/") if name else None


def service_row(unit: dict[str, str]) -> str:
    """Describe resource headroom and cumulative cgroup limit events.

    Parameters
    ----------
    unit : dict[str, str]
        Unit properties from the manager probe.

    Returns
    -------
    str
        The unit's state, memory and task headroom, and limit counters.
    """
    if not unit or unit.get("LoadState") == "not-found":
        return "Unavailable: service not found or systemctl probe failed"
    state = unit.get("ActiveState", "unknown")
    if state != "active":
        return f"{state}/{unit.get('SubState', 'unknown')}"
    return _active_service_row(unit, state)


def _active_service_row(unit: dict[str, str], state: str) -> str:
    """Describe a running unit's memory, task and cgroup counters.

    Parameters
    ----------
    unit : dict[str, str]
        Unit properties from the manager probe.
    state : str
        The unit's active state.

    Returns
    -------
    str
        Memory and task headroom, plus any cgroup counters.
    """
    result = (
        f"{state}; memory {gib(unit.get('MemoryCurrent'))}, "
        f"high/max {gib(unit.get('MemoryHigh'))}/{gib(unit.get('MemoryMax'))}; "
        f"tasks {unit.get('TasksCurrent', '?')}/{unit.get('TasksMax', '?')}"
    )
    path = cgroup(unit)
    if path is None:
        return result + "; cgroup unavailable"
    result += _limit_events(path)
    swap = unit.get("MemorySwapCurrent", "")
    if swap.isdigit() and int(swap):
        result += f"; swap {gib(swap)}"
    return result


def _limit_events(path: Path) -> str:
    """Describe a cgroup's cumulative memory and task limit events.

    Parameters
    ----------
    path : Path
        The unit's cgroup directory.

    Returns
    -------
    str
        Rendered limit counters, or an explicit unavailable note.
    """
    memory = procfs_api.fields(procfs_api.read(path / "memory.events"))
    pids = procfs_api.fields(procfs_api.read(path / "pids.events"))
    if not memory or not pids:
        return "; event counters unavailable"
    return (
        f"; events: throttle={memory.get('high', 0):,}, "
        f"task-hit={pids.get('max', 0):,}, OOM={memory.get('oom', 0):,}, "
        f"OOM-kill={memory.get('oom_kill', 0):,}"
    )
