"""Report the scratch-sweep and uv-cache-prune user timers.

Unit properties give each row its health. The sweep's own journal summary says
whether its last run was a dry run, which removes nothing.
"""

import json
import re

import sysdoctor.activity as activity_api
import sysdoctor.command as command_api
import sysdoctor.host as host_api
import sysdoctor.units as unit_api

SWEEP = "stale-scratch-sweep"
PRUNE = "uv-cache-prune"
SUMMARY = re.compile(
    r"^(would remove|removed) (\d+) directories, about (\d{1,20}) bytes"
)


def _summary(record: str) -> re.Match[str] | None:
    """Read a run summary from one JSON journal record.

    Returns
    -------
    re.Match[str] | None
        The summary's verb, directory count and bytes, or ``None``.
    """
    try:
        message = json.loads(record)["MESSAGE"]
    except ValueError, KeyError, TypeError:
        return None
    return SUMMARY.match(message) if isinstance(message, str) else None


def _sweep_mode(timeout: float) -> str:
    """Say whether the sweep's newest summary was from a dry run.

    Returns
    -------
    str
        A semicolon-led note, empty when the newest run removed for real.
    """
    output = activity_api.journal_output(command_api.SWEEP_JOURNAL, timeout)
    if output is None:
        return "; run mode unknown: journal unavailable"
    for record in reversed(output.splitlines()):
        if found := _summary(record):
            if found[1] != "would remove":
                return ""
            size = unit_api.gib(int(found[3]))
            return f"; dry run: would remove {found[2]} directories, {size}"
    return "; run mode unknown: no run summary in the journal"


def _has_succeeded(service: dict[str, str]) -> bool:
    """Report whether the manager remembers a successful run of a loaded unit.

    Returns
    -------
    bool
        Whether a finished run is recorded and it succeeded.
    """
    if not service.get("ExecMainExitTimestamp"):
        return False
    return (service.get("LoadState"), service.get("Result")) == ("loaded", "success")


def timer_rows(
    units: dict[str, dict[str, str]], timeout: float
) -> list[tuple[str, str]]:
    """Render the sweep and prune timer rows.

    Parameters
    ----------
    units : dict[str, dict[str, str]]
        Properties for every probed unit.
    timeout : float
        Journal probe budget in seconds.

    Returns
    -------
    list[tuple[str, str]]
        The ``Scratch sweep`` and ``uv cache prune`` rows.

    Examples
    --------
    >>> timer_rows({}, 3)[0]
    ('Scratch sweep', 'Unavailable: the user manager could not be queried')
    """
    sweep = host_api.timer_health(units, SWEEP)
    if _has_succeeded(units.get(f"{SWEEP}.service", {})):
        sweep += _sweep_mode(timeout)
    return [
        ("Scratch sweep", sweep),
        ("uv cache prune", host_api.timer_health(units, PRUNE)),
    ]
