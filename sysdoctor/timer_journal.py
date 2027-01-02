"""Read the stale-scratch sweep's summaries from the user's journal.

``summaries`` runs the fixed read in ``command_journals`` and turns its records
into the typed values that ``timers`` weighs; it alone knows the journal's
field names and the summary's wording.
"""

import re

import sysdoctor.command as command_api
import sysdoctor.journal as journal_api
import sysdoctor.timers as timers_api

# The digits are ASCII, as the journal read's own filter requires.
SUMMARY = re.compile(
    r"^(would remove|removed) ([0-9]+) directories, about ([0-9]{1,20}) bytes"
)


def _summary(line: str) -> timers_api.Summary | None:
    """Read one record as a run's summary.

    Returns
    -------
    sysdoctor.timers.Summary | None
        The summary, or ``None`` for any other record.
    """
    entry = journal_api.entry(line)
    if entry is None or not (found := SUMMARY.match(entry[1])):
        return None
    run = timers_api.SweepRun(found[1] == "would remove", int(found[2]), int(found[3]))
    invocation = entry[2].get("_SYSTEMD_INVOCATION_ID")
    return timers_api.Summary(invocation if isinstance(invocation, str) else None, run)


def summaries(
    timeout: float, read: journal_api.JournalReader
) -> list[timers_api.Summary] | None:
    """Read the sweep's recent run summaries, oldest first.

    Parameters
    ----------
    timeout : float
        Journal probe budget in seconds.
    read : sysdoctor.journal.JournalReader
        Runs the journal read.

    Returns
    -------
    list[sysdoctor.timers.Summary] | None
        The summaries, or ``None`` when the journal could not be read.

    Examples
    --------
    >>> summaries(3, lambda argv, timeout: "")
    []
    """
    output = read(command_api.SWEEP_JOURNAL, timeout)
    if output is None:
        return None
    return [item for line in output.splitlines() if (item := _summary(line))]
