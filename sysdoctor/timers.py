"""Report the scratch-sweep and uv-cache-prune user timers.

Unit properties give each row its health. The sweep's own journal summary says
whether its last run was a dry run, which removes nothing. A summary is that
run's only when it carries the service's invocation identifier.
"""

import re

import sysdoctor.activity as activity_api
import sysdoctor.command as command_api
import sysdoctor.host as host_api
import sysdoctor.journal as journal_api
import sysdoctor.units as unit_api

SWEEP = "stale-scratch-sweep"
PRUNE = "uv-cache-prune"
SUMMARY = re.compile(
    r"^(would remove|removed) (\d+) directories, about (\d{1,20}) bytes"
)


def _sweep_mode(
    invocation: str, timeout: float, read: journal_api.JournalReader
) -> str:
    """Say whether the sweep's last run was a dry run.

    Only a summary from that invocation is its own. Times cannot tell: a start
    is given in whole seconds, and the journal may have lost the run's line and
    kept an earlier one from the same second.

    Returns
    -------
    str
        A semicolon-led note, empty when the last run removed for real.
    """
    if not invocation:
        return "; run mode unknown: run identity unreadable"
    output = read(command_api.SWEEP_JOURNAL, timeout)
    if output is None:
        return "; run mode unknown: journal unavailable"
    for record in reversed(output.splitlines()):
        entry = journal_api.entry(record)
        if entry is None or entry[2].get("_SYSTEMD_INVOCATION_ID") != invocation:
            continue
        if found := SUMMARY.match(entry[1]):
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
    units: dict[str, dict[str, str]],
    timeout: float,
    read: journal_api.JournalReader = activity_api.journal_output,
) -> list[tuple[str, str]]:
    """Render the sweep and prune timer rows.

    Parameters
    ----------
    units : dict[str, dict[str, str]]
        Properties for every probed unit.
    timeout : float
        Journal probe budget in seconds.
    read : sysdoctor.journal.JournalReader
        Runs the sweep's journal read.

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
    service = units.get(f"{SWEEP}.service", {})
    if _has_succeeded(service):
        sweep += _sweep_mode(service.get("InvocationID", ""), timeout, read)
    return [
        ("Scratch sweep", sweep),
        ("uv cache prune", host_api.timer_health(units, PRUNE)),
    ]
