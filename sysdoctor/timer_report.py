"""Word the rows for the scratch-sweep and uv-cache-prune user timers.

Unit properties give each row its health, through ``host``. The sweep's row
also says when its last run removed nothing, or why that cannot be told.
"""

import functools

import sysdoctor.activity as activity_api
import sysdoctor.host as host_api
import sysdoctor.journal as journal_api
import sysdoctor.timer_journal as timer_journal_api
import sysdoctor.timers as timers_api
import sysdoctor.units as unit_api

SWEEP = "stale-scratch-sweep"
PRUNE = "uv-cache-prune"
_UNKNOWN = {
    timers_api.Unknown.NO_IDENTITY: "run identity unreadable",
    timers_api.Unknown.NO_JOURNAL: "journal unavailable",
    timers_api.Unknown.NO_SUMMARY: "no run summary in the journal",
}


def _sweep_note(found: timers_api.SweepRun | timers_api.Unknown) -> str:
    """Word what is known of the last sweep.

    Returns
    -------
    str
        A semicolon-led note, empty when the last run removed for real.
    """
    match found:
        case timers_api.Unknown():
            return f"; run mode unknown: {_UNKNOWN[found]}"
        case timers_api.SweepRun(is_dry=True, directories=count, size_bytes=size):
            return f"; dry run: would remove {count} directories, {unit_api.gib(size)}"
        case _:
            return ""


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
    if host_api.last_run_succeeded(service):
        summaries = functools.partial(timer_journal_api.summaries, timeout, read)
        found = timers_api.last_run(service.get("InvocationID", ""), summaries)
        sweep += _sweep_note(found)
    return [
        ("Scratch sweep", sweep),
        ("uv cache prune", host_api.timer_health(units, PRUNE)),
    ]
