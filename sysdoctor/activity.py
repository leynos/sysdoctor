"""Read Lody, CodeGraph and cleanup activity for the ``sysdoctor`` dashboard.

The module reports recent log signals, the Lody daemon's WebAssembly memory and
event-loop readings, the dedicated engine's indexing evidence, and the latest
cleanup sweep. Every probe is bounded, and a failed probe is reported as
unavailable rather than as an empty journal.
"""

import dataclasses
import datetime as dt
import gzip
import json
import os
import re
import time
import zlib
from pathlib import Path

import sysdoctor.command as command_api

LOG_BUDGET = 8 * 1024**2
ACTIVITY_LOG_NAME = re.compile(r"\d{4}-\d{2}-\d{2}\.log(?:\.\d+)?(?:\.gz)?$")
LOG_SIGNALS = {
    "sync failures": "sync failed",
    "append failures": "local append failed",
    "heartbeats": "heartbeat written",
}
INDEXING_MARKERS = (
    "Indexed ",
    "Re-embedded ",
    "[QueryEngine] Embedded ",
    "Indexing workspace:",
)
CLEANUP_PREFIX = "rust-cleanup-event "


@dataclasses.dataclass(frozen=True, slots=True)
class _LogChunk:
    """One bounded slice of a retained Lody log."""

    text: str
    truncated: bool


@dataclasses.dataclass(slots=True)
class _SignalScan:
    """Mutable accumulator for one window of Lody log signals."""

    cutoff: float
    patterns: dict[str, str]
    counts: dict[str, int]
    seen: set[str]

    def add(self, text: str) -> None:
        """Count each signal line once, ignoring old or repeated records.

        Parameters
        ----------
        text : str
            Decoded lines from one retained log.
        """
        for line in text.splitlines():
            self._add_line(line)

    def _add_line(self, line: str) -> None:
        """Count one line's signals when it is new and inside the window."""
        stamp = line_timestamp(line)
        if stamp is None:
            return
        if stamp < self.cutoff or line in self.seen:
            return
        self._count_signals(line.lower(), line)

    def _count_signals(self, lowered: str, line: str) -> None:
        """Increment each signal named in one new line."""
        for name, pattern in self.patterns.items():
            if pattern in lowered:
                self.counts[name] += 1
                self.seen.add(line)


def log_activity(window: float) -> str:
    """Count recent Lody signals with bounded scanning across rotated logs.

    Parameters
    ----------
    window : float
        Look-back window in minutes.

    Returns
    -------
    str
        Per-signal counts, prefixed when any log could only be partly read.
    """
    cutoff = time.time() - window * 60
    paths = recent_logs(cutoff)
    if not paths:
        return f"No recently modified Lody logs found (window {window:g}m)"
    scan = _SignalScan(cutoff, LOG_SIGNALS, dict.fromkeys(LOG_SIGNALS, 0), set())
    incomplete = False
    for path in sorted(paths):
        try:
            chunk = log_chunk(path)
        except OSError, EOFError, zlib.error:
            incomplete = True
            continue
        scan.add(chunk.text)
        incomplete = incomplete or chunk.truncated
    prefix = "Partial scan; at least " if incomplete else ""
    counts = ", ".join(f"{number} {name}" for name, number in scan.counts.items())
    return f"{prefix}last {window:g}m: {counts}"


@dataclasses.dataclass(frozen=True, slots=True)
class LogScan:
    """Recent Lody logs and how many candidates could not be examined."""

    paths: list[Path]
    unreadable: int = 0


def scan_logs(cutoff: float, directory: Path | None = None) -> LogScan:
    """List retained Lody logs modified inside the window, counting failures.

    Parameters
    ----------
    cutoff : float
        Oldest modification time, as epoch seconds.
    directory : Path | None
        The directory to list, or ``None`` for ``~/.lody/logs``.

    Returns
    -------
    LogScan
        Log and archive paths whose modification time is recent enough, and
        the number of candidates whose ``stat`` failed and so were not judged.
    """
    paths = []
    unreadable = 0
    for path in (directory or Path.home() / ".lody/logs").glob("*.log*"):
        try:
            recent = path.stat().st_mtime >= cutoff
        except OSError:
            unreadable += 1
            continue
        if recent and ACTIVITY_LOG_NAME.fullmatch(path.name):
            paths.append(path)
    return LogScan(paths, unreadable)


def recent_logs(cutoff: float) -> list[Path]:
    """List retained Lody logs modified inside the window.

    Parameters
    ----------
    cutoff : float
        Oldest modification time, as epoch seconds.

    Returns
    -------
    list[Path]
        Log and archive paths whose modification time is recent enough;
        candidates that cannot be examined are omitted.
    """
    return scan_logs(cutoff).paths


def log_chunk(path: Path) -> _LogChunk:
    """Read a bounded slice of one retained log, newest content last.

    Parameters
    ----------
    path : Path
        Log or gzip archive to read.

    Returns
    -------
    _LogChunk
        The decoded slice and whether older content was dropped.
    """
    if path.suffix == ".gz":
        with gzip.open(path, "rb") as stream:
            data = stream.read(LOG_BUDGET + 1)
        return _LogChunk(
            data[:LOG_BUDGET].decode(errors="replace"),
            len(data) > LOG_BUDGET,
        )
    with path.open("rb") as stream:
        size = stream.seek(0, os.SEEK_END)
        stream.seek(max(0, size - LOG_BUDGET))
        data = stream.read(LOG_BUDGET)
    return _LogChunk(data.decode(errors="replace"), size > LOG_BUDGET)


def line_timestamp(line: str) -> float | None:
    """Read a log line's leading timestamp as epoch seconds.

    Parameters
    ----------
    line : str
        One log line.

    Returns
    -------
    float | None
        The parsed timestamp, or ``None`` when the line has none.
    """
    try:
        return dt.datetime.fromisoformat(line[:24]).timestamp()
    except ValueError:
        return None


def _has_indexing_marker(line: str) -> bool:
    """Recognize indexing evidence in one JSON journal message.

    Parameters
    ----------
    line : str
        One JSON journal record.

    Returns
    -------
    bool
        Whether the record's message carries an indexing marker.
    """
    try:
        record = json.loads(line)
    except ValueError:
        return False
    if not isinstance(record, dict):
        return False
    message = record.get("MESSAGE", "")
    # journalctl encodes ANSI-bearing engine messages as byte arrays.
    if isinstance(message, list):
        try:
            message = bytes(message).decode("utf-8", errors="replace")
        except TypeError, ValueError:
            return False
    return isinstance(message, str) and any(
        marker in message for marker in INDEXING_MARKERS
    )


def journal_output(argv: list[str], timeout: float) -> str | None:
    """Run one allowlisted journal read, keeping failure apart from no match.

    Returns
    -------
    str | None
        The records, empty when nothing matched, or ``None`` when it failed.
    """
    code, output, complained = command_api.run_probe(argv, timeout)
    empty = command_api.silent_empty(code, output, complained=complained)
    failed = command_api.probe_failed(code, complained=complained, empty=empty)
    return None if failed else output


def indexing(timeout: float) -> str:
    """Check the dedicated engine's system journal without printing messages.

    Parameters
    ----------
    timeout : float
        Maximum seconds to wait for the journal probe.

    Returns
    -------
    str
        Recent indexing evidence, a quiet sampled tail, or unavailable
        evidence when journal access or the probe fails.
    """
    output = journal_output(command_api.ENGINE_JOURNAL, timeout)
    if output is None:
        return "indexing activity unavailable"
    for line in reversed(output.splitlines()):
        if _has_indexing_marker(line):
            return "indexing activity recorded in last 5m"
    return "no indexing activity in sampled journal tail"


def cleanup_activity(timeout: float) -> str:
    """Report the latest structured sweep result without exposing journal prose.

    Parameters
    ----------
    timeout : float
        Maximum seconds to wait for the journal probe.

    Returns
    -------
    str
        The last completed sweep's counters, or an explicit unavailable
        result when the journal cannot be read.
    """
    code, output = command_api.command(command_api.CLEANUP_JOURNAL, timeout)
    if code != 0:
        return "Unavailable: rust-cleanup journal probe failed"
    for event, stamp in reversed(_cleanup_events(output)):
        if _is_completed_sweep(event):
            return _sweep_row(event, stamp)
    return "No completed sweep in sampled journal tail"


def _cleanup_events(output: str) -> list[tuple[dict, str]]:
    """Decode every structured cleanup event in the sampled journal tail.

    Parameters
    ----------
    output : str
        JSON journal records from the cleanup unit.

    Returns
    -------
    list[tuple[dict, str]]
        Event payloads and their rendered timestamps, oldest first.
    """
    events = []
    for line in output.splitlines():
        event = _cleanup_event(line)
        if event is not None:
            events.append(event)
    return events


def _is_completed_sweep(event: dict) -> bool:
    """Report whether an event finishes a cleanup sweep.

    Parameters
    ----------
    event : dict
        Decoded cleanup event payload.

    Returns
    -------
    bool
        Whether the event is a finished sweep.
    """
    return event.get("operation") == "sweep" and event.get("lifecycle") == "finish"


def _sweep_row(event: dict, stamp: str) -> str:
    """Render one completed sweep's counters.

    Parameters
    ----------
    event : dict
        Decoded cleanup event payload.
    stamp : str
        Rendered event timestamp.

    Returns
    -------
    str
        The sweep's outcome and counters.
    """
    return (
        f"last sweep {stamp}: outcome={event.get('outcome', '?')}, "
        f"scanned={event.get('scanned', '?')}, "
        f"deleted={event.get('deleted', '?')}, "
        f"unidentified={event.get('unidentified', '?')}, "
        f"dry-run={event.get('dry_run', '?')}"
    )


def _cleanup_event(line: str) -> tuple[dict, str] | None:
    """Decode one structured cleanup event and its rendered timestamp.

    Parameters
    ----------
    line : str
        One JSON journal record.

    Returns
    -------
    tuple[dict, str] | None
        The event payload and local timestamp, or ``None`` when the record is
        not a cleanup event.
    """
    try:
        record = json.loads(line)
        if not isinstance(record, dict):
            return None
        message = record.get("MESSAGE", "")
        if not isinstance(message, str) or not message.startswith(CLEANUP_PREFIX):
            return None
        event = json.loads(message.removeprefix(CLEANUP_PREFIX))
        if not isinstance(event, dict):
            return None
        stamp = dt.datetime.fromtimestamp(
            int(record["__REALTIME_TIMESTAMP"]) / 1e6, dt.UTC
        )
    except ValueError, KeyError, TypeError:
        return None
    return event, stamp.astimezone().isoformat(timespec="seconds")
