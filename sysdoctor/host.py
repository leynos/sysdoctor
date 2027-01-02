"""Read host and systemd state for the ``sysdoctor`` dashboard.

The module reads procfs, cgroup counters and unit properties. Owner services
and the dedicated system engine are probed separately, so a failed manager
omits only its own units instead of blanking the dashboard.
"""

import time
from pathlib import Path

import sysdoctor.command as command_api
import sysdoctor.procfs as procfs_api
import sysdoctor.timers as timers_api


def sample() -> dict:
    """Sample host CPU and paging counters without starting another process.

    Returns
    -------
    dict
        The CPU jiffy counters, the paging counters, and the sample time.
    """
    cpu = procfs_api.read(Path("/proc/stat")).splitlines()
    return {
        "cpu": [int(n) for n in cpu[0].split()[1:9]] if cpu else [],
        "vm": procfs_api.fields(procfs_api.read(Path("/proc/vmstat"))),
        "time": time.monotonic(),
    }


def services(timeout: float) -> dict[str, dict[str, str]]:
    """Read owner services and the dedicated system engine independently.

    Parameters
    ----------
    timeout : float
        Maximum seconds for each manager's read-only probe.

    Returns
    -------
    dict[str, dict[str, str]]
        Properties keyed by unit name. A failed manager probe omits only
        that manager's units, preserving evidence from the other manager.
    """
    owner_units = tuple(
        unit for unit in command_api.UNITS if unit != command_api.CODEGRAPH_UNIT
    )
    result = _manager_services(
        ("--user",), owner_units, command_api.SERVICE_PROPERTIES, timeout
    )
    result.update(
        _manager_services(
            (),
            (command_api.CODEGRAPH_UNIT,),
            command_api.SERVICE_PROPERTIES,
            timeout,
        )
    )
    return result


def _manager_services(
    scope: tuple[str, ...],
    units: tuple[str, ...],
    properties: str,
    timeout: float,
) -> dict[str, dict[str, str]]:
    """Read one systemd manager's unit properties independently.

    Parameters
    ----------
    scope : tuple[str, ...]
        Manager selector, such as ``("--user",)``.
    units : tuple[str, ...]
        Units whose properties are read.
    properties : str
        Comma-separated property list.
    timeout : float
        Maximum seconds for the probe.

    Returns
    -------
    dict[str, dict[str, str]]
        Properties keyed by unit name; empty when the probe fails.
    """
    code, output = command_api.command(
        ["systemctl", *scope, "show", *units, f"--property={properties}"], timeout
    )
    if code != 0:
        return {}
    result = {}
    for block in output.strip().split("\n\n"):
        values = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        if values.get("Id"):
            result[values["Id"]] = values
    return result


def cleanup_health(units: dict[str, dict[str, str]]) -> str:
    """Assess the timer and oneshot result without mistaking idle for failure.

    Parameters
    ----------
    units : dict[str, dict[str, str]]
        Properties for every probed unit.

    Returns
    -------
    str
        The cleanup service's last run, the timer state, and any warnings.
    """
    service = units.get("rust-cleanup.service", {})
    timer = units.get("rust-cleanup.timer", {})
    if _cleanup_unavailable(service, timer):
        return "Unavailable: rust-cleanup service/timer missing or probe failed"
    running = _is_running(service)
    warnings = _cleanup_warnings(service, timer, running=running)
    headline = (
        "WARNING: " + "; ".join(warnings)
        if warnings
        else ("Running" if running else "Healthy (oneshot idle)")
    )
    return (
        f"{headline}; timer {timer.get('ActiveState', '?')}/"
        f"{timer.get('SubState', '?')}; {_cleanup_detail(service, running=running)}; "
        f"last timer trigger {timer.get('LastTriggerUSec') or 'never'}"
    )


_LOADS = {"loaded": timers_api.Load.LOADED, "not-found": timers_api.Load.NOT_FOUND}
_AUTOSTARTS = {
    "enabled": timers_api.Autostart.PERSISTENT,
    "enabled-runtime": timers_api.Autostart.UNTIL_REBOOT,
}


def _timer_service(unit: dict[str, str]) -> timers_api.Service:
    """Translate a oneshot service's properties.

    Returns
    -------
    sysdoctor.timers.Service
        The service as plain values.
    """
    activity = timers_api.Activity.IDLE
    if unit.get("ActiveState") == "failed":
        activity = timers_api.Activity.FAILED
    elif _is_running(unit):
        activity = timers_api.Activity.RUNNING
    return timers_api.Service(
        load=_LOADS.get(unit.get("LoadState", ""), timers_api.Load.OTHER),
        activity=activity,
        has_success_result=unit.get("Result") == "success",
        has_zero_exit=unit.get("ExecMainStatus") == "0",
        invocation=unit.get("InvocationID", ""),
        load_word=unit.get("LoadState"),
        state_word=unit.get("ActiveState"),
        result_word=unit.get("Result"),
        exit_word=unit.get("ExecMainStatus"),
        started=unit.get("ExecMainStartTimestamp"),
        finished=unit.get("ExecMainExitTimestamp"),
    )


def _timer(unit: dict[str, str]) -> timers_api.Timer:
    """Translate a timer's properties.

    Returns
    -------
    sysdoctor.timers.Timer
        The timer as plain values.
    """
    return timers_api.Timer(
        load=_LOADS.get(unit.get("LoadState", ""), timers_api.Load.OTHER),
        is_active=unit.get("ActiveState") == "active",
        autostart=_AUTOSTARTS.get(
            unit.get("UnitFileState", ""), timers_api.Autostart.OFF
        ),
        load_word=unit.get("LoadState"),
        state_word=unit.get("ActiveState"),
        substate_word=unit.get("SubState"),
        autostart_word=unit.get("UnitFileState"),
        last_trigger=unit.get("LastTriggerUSec"),
    )


def timer_units(
    units: dict[str, dict[str, str]], stem: str
) -> tuple[timers_api.Service | None, timers_api.Timer | None]:
    """Translate one user timer and its oneshot service for ``timers.assess``.

    Parameters
    ----------
    units : dict[str, dict[str, str]]
        Properties for every probed unit.
    stem : str
        The units' shared name, without ``.service`` or ``.timer``.

    Returns
    -------
    tuple[sysdoctor.timers.Service | None, sysdoctor.timers.Timer | None]
        The pair, with ``None`` for a unit the manager did not answer about.

    Examples
    --------
    >>> timer_units({}, "a")
    (None, None)
    """
    service = units.get(f"{stem}.service")
    timer = units.get(f"{stem}.timer")
    return (
        _timer_service(service) if service else None,
        _timer(timer) if timer else None,
    )


def _cleanup_unavailable(
    service: dict[str, str],
    timer: dict[str, str],
) -> bool:
    """Report whether the cleanup units are missing or unprobed.

    Parameters
    ----------
    service : dict[str, str]
        Cleanup service properties.
    timer : dict[str, str]
        Cleanup timer properties.

    Returns
    -------
    bool
        Whether either unit is absent from the manager's response.
    """
    if not service or not timer:
        return True
    return any(unit.get("LoadState") == "not-found" for unit in (service, timer))


def _is_running(service: dict[str, str]) -> bool:
    """Report whether the cleanup oneshot is mid-run.

    Parameters
    ----------
    service : dict[str, str]
        Cleanup service properties.

    Returns
    -------
    bool
        Whether the service is activating, active, or deactivating.
    """
    return service.get("ActiveState", "unknown") in {
        "activating",
        "active",
        "deactivating",
    }


def _cleanup_warnings(
    service: dict[str, str],
    timer: dict[str, str],
    *,
    running: bool,
) -> list[str]:
    """Collect the cleanup warnings for an available service and timer.

    Parameters
    ----------
    service : dict[str, str]
        Cleanup service properties.
    timer : dict[str, str]
        Cleanup timer properties.
    running : bool
        Whether the cleanup oneshot is mid-run.

    Returns
    -------
    list[str]
        Operator-facing warnings, in the order they should be reported.
    """
    warnings = _timer_warnings(timer)
    warnings.extend(_service_warnings(service, running=running))
    if not timer.get("LastTriggerUSec") and not running:
        warnings.append("no timer run recorded")
    return warnings


def _timer_warnings(timer: dict[str, str]) -> list[str]:
    """Collect the warnings that describe the cleanup timer.

    Parameters
    ----------
    timer : dict[str, str]
        Cleanup timer properties.

    Returns
    -------
    list[str]
        Timer state and autostart warnings.
    """
    warnings = []
    if timer.get("ActiveState") != "active":
        warnings.append(f"timer {timer.get('ActiveState', 'unknown')}")
    file_state = timer.get("UnitFileState")
    if file_state not in {"enabled", "enabled-runtime"}:
        warnings.append(f"timer autostart {timer.get('UnitFileState', 'unknown')}")
    elif file_state == "enabled-runtime":
        warnings.append("timer enabled only until reboot")
    return warnings


def _service_failed(state: str, result: str, *, running: bool) -> bool:
    """Report whether the cleanup service failed or never succeeded.

    Parameters
    ----------
    state : str
        Service active state.
    result : str
        Last recorded service result.
    running : bool
        Whether the cleanup oneshot is mid-run.

    Returns
    -------
    bool
        Whether the service state or result indicates a failure.
    """
    if state == "failed":
        return True
    return not running and result != "success"


def _service_warnings(service: dict[str, str], *, running: bool) -> list[str]:
    """Collect the warnings that describe the last cleanup run.

    Parameters
    ----------
    service : dict[str, str]
        Cleanup service properties.
    running : bool
        Whether the cleanup oneshot is mid-run.

    Returns
    -------
    list[str]
        Failure or unexpected-exit warnings.
    """
    state = service.get("ActiveState", "unknown")
    result = service.get("Result", "unknown")
    exit_status = service.get("ExecMainStatus", "unknown")
    if _service_failed(state, result, running=running):
        return [f"service {state}; result={result}, exit={exit_status}"]
    if not running and exit_status != "0":
        return [f"last exit={exit_status}"]
    return []


def _cleanup_detail(service: dict[str, str], *, running: bool) -> str:
    """Describe the current or last cleanup run.

    Parameters
    ----------
    service : dict[str, str]
        Cleanup service properties.
    running : bool
        Whether the cleanup oneshot is mid-run.

    Returns
    -------
    str
        The run's start, or its last result and finish time.
    """
    if running:
        return f"run started {service.get('ExecMainStartTimestamp') or 'unknown'}"
    return (
        f"last result={service.get('Result', 'unknown')}, "
        f"exit={service.get('ExecMainStatus', 'unknown')}; "
        f"finished {service.get('ExecMainExitTimestamp') or 'unknown'}"
    )
