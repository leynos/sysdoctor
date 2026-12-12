"""Read Lody's own log files for the supervised ``sysdoctor`` row.

The runner keeps the worker's output out of the journal, so its ``[event-loop]``
readings live in ``~/.lody/logs``: in the live log and, because Lody rotates
the day's log mid-day, in ``<date>.log.gz`` archives. Reads are bounded, and the
result says three different things apart: logs that could not be read, content
that was read but discarded to stay within the bound, and a complete read.
"""

import dataclasses
from pathlib import Path

import sysdoctor.activity as activity_api
import sysdoctor.lody_archive as archive_api

MIB = 1024**2


@dataclasses.dataclass(frozen=True, slots=True)
class LogText:
    """Text read from Lody's logs, with what could not be read or was cut.

    ``failed`` counts logs that could not be read. ``truncated`` counts logs
    whose older content was discarded, and ``retained`` is the smallest newest
    slice kept from such a log, in bytes.
    """

    text: str
    read: int = 0
    failed: int = 0
    truncated: int = 0
    retained: int = 0


def _chosen_logs(paths: list[Path]) -> tuple[list[Path], int]:
    """Pick the logs to read, bounding how many archives are decompressed.

    Returns
    -------
    tuple[list[Path], int]
        The paths, oldest first, and how many archives were left out because
        only the newest ``MAX_ARCHIVES`` are read.
    """
    archives = sorted((p for p in paths if p.suffix == ".gz"), reverse=True)
    kept = archives[: archive_api.MAX_ARCHIVES]
    plain = [path for path in paths if path.suffix != ".gz"]
    return sorted(plain + kept), len(archives) - len(kept)


def _log_slice(path: Path) -> tuple[str, bool, int]:
    """Read a log's bounded newest text, streaming an archive's tail.

    Returns
    -------
    tuple[str, bool, int]
        The newest slice, whether older content was dropped, and the byte
        budget that applied.
    """
    if path.suffix == ".gz":
        tail = archive_api.gzip_tail(path)
        return tail.text, tail.truncated, archive_api.TAIL_BYTES
    chunk = activity_api.log_chunk(path)
    return chunk.text, chunk.truncated, activity_api.LOG_BUDGET


def log_text(since: float) -> LogText:
    """Read bounded text from Lody's own logs modified since a moment.

    Parameters
    ----------
    since : float
        Oldest modification time, as epoch seconds.

    Returns
    -------
    LogText
        The newest slice of each recently modified log, oldest file first,
        with NUL bytes removed: Lody's log files can hold them (a sparse or
        torn write), which makes tools treat the file as binary and can
        detach a timestamp from its line. Rotated names such as ``.log.1``
        are read, and so is the newest tail of each ``.log.gz`` archive,
        because Lody rotates the live log into one mid-day. Logs that cannot
        be read (including corrupt or oversized archives and archives beyond
        the count bound) and a log directory that cannot be listed are
        counted in ``failed``, so that a caller can tell unreadable logs from
        a quiet worker. Logs whose older content was discarded are counted in
        ``truncated`` instead, which is not a failure.
    """
    try:
        next((Path.home() / ".lody/logs").iterdir(), None)
    except FileNotFoundError:
        pass  # No log yet is a quiet worker, not a failure.
    except OSError:
        # ``Path.glob`` swallows a refused listing and returns nothing, which
        # would otherwise be indistinguishable from a worker that logged nothing.
        return LogText("", failed=1)
    scan = activity_api.scan_logs(since)
    paths, omitted = _chosen_logs(scan.paths)
    chunks = []
    budgets = []
    failed = scan.unreadable + omitted
    for path in paths:
        try:
            text, is_cut, budget = _log_slice(path)
        except archive_api.ARCHIVE_ERRORS:
            failed += 1
            continue
        chunks.append(text.replace("\0", ""))
        if is_cut:
            budgets.append(budget)
    return LogText(
        "\n".join(chunks),
        read=len(chunks),
        failed=failed,
        truncated=len(budgets),
        retained=min(budgets, default=0),
    )


def _retained(logs: LogText) -> str:
    """Render the newest slice kept from a cut log, in MiB.

    Returns
    -------
    str
        The size, such as ``8 MiB``.
    """
    return f"{logs.retained / MIB:g} MiB"


def cut_off_quiet(logs: LogText) -> str:
    """Say that no reading survived a scan that discarded earlier content.

    Returns
    -------
    str
        A row phrase that does not claim the worker has logged nothing.
    """
    return (
        f"No [event-loop] reading in the newest {_retained(logs)} of Lody's "
        "logs; earlier content was not scanned"
    )


def gaps_suffix(logs: LogText, *, has_readings: bool) -> str:
    """Render what the read could not see.

    Parameters
    ----------
    logs : LogText
        What the read returned.
    has_readings : bool
        Whether a reading survived; the discarded-content note is then needed
        beside it, and otherwise ``cut_off_quiet`` already states it.

    Returns
    -------
    str
        Semicolon-led notes for unreadable logs and discarded content.
    """
    notes = ""
    if logs.failed:
        notes += (
            f"; Partial: {logs.failed} of {logs.read + logs.failed} Lody logs "
            "could not be read"
        )
    if logs.truncated and has_readings:
        notes += (
            f"; Incomplete scan: earlier content was not scanned beyond the "
            f"newest {_retained(logs)} of each cut log"
        )
    return notes
