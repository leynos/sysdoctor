"""Word the rows for the scratch-sweep and uv-cache-prune user timers.

``host`` translates the unit properties and ``timers`` judges them; every word
of the two rows is here. The sweep's row also says when its last run removed
nothing, or why that cannot be told.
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


_HEADLINES = {
    timers_api.Health.UNAVAILABLE: (
        "Unavailable: the user manager could not be queried"
    ),
    timers_api.Health.NOT_INSTALLED: "Not installed",
    timers_api.Health.RUNNING: "Running",
    timers_api.Health.NO_RUN: "No run since the user manager started",
    timers_api.Health.HEALTHY: "Healthy (oneshot idle)",
}
_KINDS = {timers_api.UnitKind.SERVICE: "service", timers_api.UnitKind.TIMER: "timer"}


def _or(word: str | None, missing: str) -> str:
    """Print the manager's word, or ``missing`` when it gave none.

    Returns
    -------
    str
        The word, which may be empty.
    """
    return missing if word is None else word


def _warning(warning: timers_api.TimerWarning) -> str:
    """Word one reason for a warning.

    Returns
    -------
    str
        The reason, as the row lists it.
    """
    match warning:
        case timers_api.NotLoaded(kind=kind, load_word=load):
            text = f"{_KINDS[kind]} unit {_or(load, 'unknown')}"
        case timers_api.TimerInactive(state_word=state):
            text = f"timer {_or(state, 'unknown')}"
        case timers_api.AutostartOff(autostart_word=autostart):
            text = f"timer autostart {_or(autostart, 'unknown')}"
        case timers_api.EnabledUntilReboot():
            text = "timer enabled only until reboot"
        case timers_api.ServiceFailed(state_word=state, result_word=result):
            words = f"result={_or(result, 'unknown')}"
            exit_word = _or(warning.exit_word, "unknown")
            text = f"service {_or(state, 'unknown')}; {words}, exit={exit_word}"
        case timers_api.NonzeroExit(exit_word=status):
            text = f"last exit={_or(status, 'unknown')}"
        case timers_api.NeverTriggered():
            text = "no timer run recorded"
    return text


def _run(
    run: timers_api.RunningSince | timers_api.NoResult | timers_api.LastRun,
) -> str:
    """Word the run under way, or how the last one ended.

    Returns
    -------
    str
        The run's part of the row.
    """
    match run:
        case timers_api.RunningSince(started=started):
            return f"run started {started or 'unknown'}"
        case timers_api.NoResult():
            return "no recorded result"
        case timers_api.LastRun(result_word=result, exit_word=status):
            return (
                f"last result={_or(result, 'unknown')}, "
                f"exit={_or(status, 'unknown')}; "
                f"finished {run.finished or 'unknown'}"
            )


def _health_text(found: timers_api.Assessment) -> str:
    """Word one timer's health.

    Returns
    -------
    str
        The headline, followed for two loaded units by the timer's state, the
        run and the last trigger.
    """
    if found.health is timers_api.Health.WARNING:
        headline = "WARNING: " + "; ".join(map(_warning, found.warnings))
    else:
        headline = _HEADLINES[found.health]
    if (detail := found.detail) is None:
        return headline
    return (
        f"{headline}; timer {_or(detail.state_word, '?')}/"
        f"{_or(detail.substate_word, '?')}; {_run(detail.run)}; "
        f"last timer trigger {detail.last_trigger or 'never'}"
    )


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
    sweep = timers_api.assess(*host_api.timer_units(units, SWEEP))
    prune = timers_api.assess(*host_api.timer_units(units, PRUNE))
    note = ""
    if sweep.has_succeeded:
        summaries = functools.partial(timer_journal_api.summaries, timeout, read)
        note = _sweep_note(timers_api.last_run(sweep.invocation, summaries))
    return [
        ("Scratch sweep", _health_text(sweep) + note),
        ("uv cache prune", _health_text(prune)),
    ]
