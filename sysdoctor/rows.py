"""Build the ``sysdoctor`` dashboard rows from one bounded snapshot.

Each section owns its own builder, so a probe that fails marks only its own row
unavailable. The dashboard hands the builders the unit properties, samples and
companion snapshots it gathered once. A builder whose section needs more reads
it itself, through the bounded probe modules or an injectable filesystem probe:
load, Lody, agents, journals, cgroup counters, disks and pressure.
"""

import dataclasses
import os
import re
import shutil
import typing as typ
from pathlib import Path

import sysdoctor.activity as activity_api
import sysdoctor.agents as agents_api
import sysdoctor.command as command_api
import sysdoctor.companions as companions_api
import sysdoctor.host as host_api
import sysdoctor.lody as lody_api
import sysdoctor.procfs as procfs_api
import sysdoctor.units as unit_api

if typ.TYPE_CHECKING:
    import argparse
    import collections.abc as cabc

CPU_SAMPLE_FIELDS = 5
TMP_MOUNT = str(Path("/") / "tmp")
DISK_MOUNTS = ("/", TMP_MOUNT)
PRESSURE_MATCH = re.compile(r"^some avg10=([\d.]+)", re.MULTILINE)


class DiskUsage(typ.Protocol):
    """The used and free byte counts a filesystem probe reports."""

    @property
    def used(self) -> int:
        """Bytes in use."""
        ...

    @property
    def free(self) -> int:
        """Bytes available to ordinary users."""
        ...


@dataclasses.dataclass(frozen=True, slots=True)
class DashboardInputs:
    """The probes and options one dashboard render consumes."""

    args: argparse.Namespace
    units: dict[str, dict[str, str]]
    cargo_cache: dict
    buildlimits: dict
    mold: str


def memory_row(memory: dict[str, int]) -> tuple[str, str]:
    """Render the host's available and total memory.

    Parameters
    ----------
    memory : dict[str, int]
        Parsed ``/proc/meminfo`` counters.

    Returns
    -------
    tuple[str, str]
        The host memory row, or an explicit unavailable row.
    """
    if "MemAvailable" in memory and "MemTotal" in memory:
        available = unit_api.gib(memory["MemAvailable"] * 1024)
        total = unit_api.gib(memory["MemTotal"] * 1024)
        return ("Host memory", f"{available} available out of {total}")
    return ("Host memory", "Unavailable: /proc/meminfo")


def swap_row(
    memory: dict[str, int],
    before: dict,
    after: dict,
) -> tuple[str, str]:
    """Render swap use and the paging rate over the sample window.

    Parameters
    ----------
    memory : dict[str, int]
        Parsed ``/proc/meminfo`` counters.
    before : dict
        Sample taken before the window.
    after : dict
        Sample taken after the window.

    Returns
    -------
    tuple[str, str]
        The swap row with its paging counters.
    """
    total = memory.get("SwapTotal")
    used = total - memory.get("SwapFree", 0) if total is not None else None
    return (
        "Swap",
        f"{unit_api.gib(used * 1024 if used is not None else None)}/"
        f"{unit_api.gib(total * 1024 if total is not None else None)} used; "
        + paging_text(before, after),
    )


def paging_text(before: dict, after: dict) -> str:
    """Render the paging rate observed across the sample window.

    Parameters
    ----------
    before : dict
        Sample taken before the window.
    after : dict
        Sample taken after the window.

    Returns
    -------
    str
        Page-in and page-out rates, or an explicit unavailable note.
    """
    elapsed = after["time"] - before["time"]
    paging = []
    for key, label in (("pswpin", "in"), ("pswpout", "out")):
        if key in before["vm"] and key in after["vm"]:
            rate = (after["vm"][key] - before["vm"][key]) * os.sysconf("SC_PAGE_SIZE")
            paging.append(f"{label} {rate / elapsed / 1024:.0f} KiB/s")
    return ", ".join(paging) or "paging counters unavailable"


def cpu_row(before: dict, after: dict) -> tuple[str, str]:
    """Render load and the sampled idle and I/O-wait shares.

    Parameters
    ----------
    before : dict
        Sample taken before the window.
    after : dict
        Sample taken after the window.

    Returns
    -------
    tuple[str, str]
        The CPU row with load and sampled utilization.
    """
    before_cpu = before["cpu"]
    after_cpu = after["cpu"]
    cpu = "CPU sample unavailable"
    if len(before_cpu) == len(after_cpu) >= CPU_SAMPLE_FIELDS:
        delta = [b - a for a, b in zip(before_cpu, after_cpu, strict=True)]
        if sum(delta) > 0:
            cpu = (
                f"sampled idle {delta[3] / sum(delta):.0%}, "
                f"I/O wait {delta[4] / sum(delta):.0%}"
            )
    load = "/".join(procfs_api.read(Path("/proc/loadavg")).split()[:3]) or "unknown"
    cpus = os.cpu_count() or "?"
    return ("CPU", f"load {load} on {cpus} logical CPUs; {cpu}")


def lody_rows(inputs: DashboardInputs) -> list[tuple[str, str]]:
    """Render every Lody row together, in the order an operator reads them.

    Parameters
    ----------
    inputs : DashboardInputs
        Probes and options for this render.

    Returns
    -------
    list[tuple[str, str]]
        The Lody service, memory, log-signal and instance rows.
    """
    unit = inputs.units.get(command_api.UNITS[0], {})
    started = unit.get("ExecMainStartTimestamp") or "unknown"
    return [
        ("Lody", unit_api.service_row(unit)),
        ("Lody memory", lody_api.lody_memory(unit, inputs.args.timeout)),
        ("Lody log signals", activity_api.log_activity(inputs.args.log_window)),
        ("Lody instance", instance_text(started)),
    ]


def codegraph_rows(inputs: DashboardInputs) -> list[tuple[str, str]]:
    """Render the CodeGraph engine, native agents and indexing evidence.

    Parameters
    ----------
    inputs : DashboardInputs
        Probes and options for this render.

    Returns
    -------
    list[tuple[str, str]]
        The engine service, agent inventory and indexing rows.
    """
    return [
        (
            "CodeGraph",
            unit_api.service_row(inputs.units.get(command_api.UNITS[1], {})),
        ),
        *agents_api.agent_rows(),
        ("CodeGraph activity", activity_api.indexing(inputs.args.timeout)),
    ]


def compiler_rows(inputs: DashboardInputs) -> list[tuple[str, str]]:
    """Render the compiler, linker, cache and cleanup assessments.

    Parameters
    ----------
    inputs : DashboardInputs
        Probes and options for this render.

    Returns
    -------
    list[tuple[str, str]]
        The buildlimits, sccache, compiler memory, linker, cache and cleanup
        rows.
    """
    units = inputs.units
    path = unit_api.cgroup(units.get(command_api.UNITS[4], {}))
    counters = procfs_api.fields(procfs_api.read(path / "memory.stat")) if path else {}
    return [
        *inputs.buildlimits["assessments"].items(),
        (
            "sccache",
            unit_api.service_row(units.get(command_api.UNITS[3], {})),
        ),
        ("Compiler memory", compiler_memory(counters)),
        ("Mold linker", inputs.mold),
        ("Cargo cache", companions_api.cargo_locks(inputs.cargo_cache)),
        ("Rust cleanup", host_api.cleanup_health(units)),
        ("Cleanup activity", activity_api.cleanup_activity(inputs.args.timeout)),
    ]


def disk_rows(
    mounts: tuple[str, ...] = DISK_MOUNTS,
    stat: cabc.Callable[[str], os.stat_result] = os.stat,
    usage: cabc.Callable[[str], DiskUsage] = shutil.disk_usage,
) -> list[tuple[str, str]]:
    """Render free space once per filesystem, in the order the mounts are given.

    A mount on the same device as an earlier one repeats its figures, so it is
    left out. When a device cannot be identified the mount is still reported,
    so a failed probe never hides a filesystem.

    Parameters
    ----------
    mounts : tuple[str, ...]
        Paths to report, in display order.
    stat : Callable[[str], os.stat_result]
        Device probe, injectable for hermetic tests.
    usage : Callable[[str], DiskUsage]
        Free-space probe, injectable for hermetic tests.

    Returns
    -------
    list[tuple[str, str]]
        One row per distinct filesystem, reporting free space and used share.
    """
    rows = []
    devices = set()
    for mount in mounts:
        try:
            device = stat(mount).st_dev
        except OSError:
            device = None
        if device is not None and device in devices:
            continue
        devices.add(device)
        rows.append(_disk_row(mount, usage))
    return rows


def _disk_row(mount: str, usage: cabc.Callable[[str], DiskUsage]) -> tuple[str, str]:
    """Render one mount's free space, or an explicit unavailable row.

    Returns
    -------
    tuple[str, str]
        The row's label and assessment.
    """
    try:
        figures = usage(mount)
    except OSError:
        return (f"Disk {mount}", "Unavailable: filesystem probe failed")
    # Match df: reserved blocks are not available to ordinary users.
    percent = figures.used / (figures.used + figures.free) * 100
    return (f"Disk {mount}", f"{unit_api.gib(figures.free)} free; {percent:.0f}% used")


def pressure_rows() -> list[tuple[str, str]]:
    """Render the host's pressure-stall metrics.

    Returns
    -------
    list[tuple[str, str]]
        The pressure row.
    """
    return [("Pressure metrics", pressure_text())]


def compiler_memory(counters: dict[str, int]) -> str:
    """Render the compiler slice's anonymous and file-cache memory.

    Parameters
    ----------
    counters : dict[str, int]
        Parsed cgroup ``memory.stat`` counters.

    Returns
    -------
    str
        Anonymous and file-cache usage for the compiler slice.
    """
    anonymous = unit_api.gib(counters.get("anon"))
    file_cache = unit_api.gib(counters.get("file"))
    return f"anon {anonymous}; file cache {file_cache}"


def instance_text(started: str) -> str:
    """Render the Lody instance's start time and counter semantics.

    Parameters
    ----------
    started : str
        Rendered unit start timestamp, or ``unknown``.

    Returns
    -------
    str
        The instance row's assessment text.
    """
    return (
        f"started {started}; limit events are cumulative for "
        "the current cgroup, not rates"
    )


def pressure_text() -> str:
    """Render the host's pressure-stall indicators.

    Returns
    -------
    str
        The 10-second ``some`` stall share per resource, or an explicit
        unavailable note.
    """
    pressure = []
    for resource in ("cpu", "memory", "io"):
        content = procfs_api.read(Path("/proc/pressure") / resource)
        match = PRESSURE_MATCH.search(content)
        if match:
            pressure.append(f"{resource} stalled {match[1]}% (10s some)")
    return "; ".join(pressure) or "PSI unavailable on this host"
