"""Stream the day's Lody logs for the lines that record restarts.

A busy day's log is far larger than the budget the other Lody rows read, and a
restart early in the day would fall outside it. This pass reads every log of
the day line by line and keeps only the lines ``lody_log_lines`` understands, so
it holds little memory. It stops at a byte cap or a time cap, and says so.
"""

import dataclasses
import gzip
import math
import time
import typing as typ
from pathlib import Path

import sysdoctor.activity as activity_api
import sysdoctor.lody_archive as archive_api
import sysdoctor.lody_log_lines as lines_api

if typ.TYPE_CHECKING:
    import collections.abc as cabc

# Decompressed bytes and seconds allowed for one pass over the day.
BYTE_CAP = 256 * 1024**2
TIME_CAP_SECONDS = 10.0
# The bytes kept of one line, and the matching lines kept from one pass.
LINE_CAP = 64 * 1024
KEPT_CAP = 50_000
# Only these components write restart lines, so other lines are never decoded.
MARKERS = (b"[daemon-runner]", b"[start]")


@dataclasses.dataclass(frozen=True, slots=True)
class RestartLines:
    """The lines that may record restarts, and what the pass could not see.

    ``failed`` counts logs that could not be read to their end. ``truncated``
    says that a cap stopped the pass before it had read everything.
    """

    text: str
    read: int = 0
    failed: int = 0
    truncated: bool = False
    newest: float = -math.inf


@dataclasses.dataclass(slots=True)
class _Pass:
    """What one pass has kept, and how much it may still read."""

    bytes_left: int
    deadline: float
    monotonic: cabc.Callable[[], float]
    kept: list[str] = dataclasses.field(default_factory=list)
    is_spent: bool = False

    def allows(self, size: int) -> bool:
        """Charge a read against the caps.

        Returns
        -------
        bool
            Whether the pass may use what was read and carry on.
        """
        self.bytes_left -= size
        self.is_spent = (
            self.is_spent
            or self.bytes_left < 0
            or len(self.kept) >= KEPT_CAP
            or self.monotonic() > self.deadline
        )
        return not self.is_spent

    def keep(self, raw: bytes) -> None:
        """Keep a line if it records a crash, an announcement or a start."""
        if not any(marker in raw for marker in MARKERS):
            return
        line = raw.decode(errors="replace").rstrip("\r\n")
        if lines_api.is_restart_line(line):
            self.kept.append(line)


def _lines(stream: typ.IO[bytes], scan: _Pass) -> cabc.Iterator[bytes]:
    """Read lines of bounded length, without the NUL bytes Lody's logs can hold.

    A long line, or a run of NUL bytes before one, is read in pieces, so that
    memory stays bounded and the line's start survives.

    Yields
    ------
    bytes
        Each line, its newline included, with the NUL bytes removed and then
        cut to ``LINE_CAP``; and whatever follows the last newline, which may
        be nothing. NUL bytes do not count towards the cap.
    """
    line = b""
    while chunk := stream.readline(LINE_CAP):
        if not scan.allows(len(chunk)):
            return
        line += chunk.replace(b"\0", b"")[: LINE_CAP - len(line)]
        if chunk.endswith(b"\n"):
            yield line
            line = b""
    yield line


def _scan_file(path: Path, scan: _Pass) -> None:
    """Keep the matching lines of one log or gzip archive."""
    opener = gzip.open if path.suffix == ".gz" else Path.open
    with opener(path, "rb") as stream:
        for line in _lines(typ.cast("typ.IO[bytes]", stream), scan):
            scan.keep(line)


def _modified(path: Path) -> float:
    """Order a log by its last write, putting one that cannot be dated last.

    Returns
    -------
    float
        The modification time, or zero.
    """
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def log_directory() -> Path:
    """Name the directory that Lody writes its logs to.

    Returns
    -------
    Path
        ``.lody/logs`` in the caller's home.
    """
    return Path.home() / ".lody/logs"


def restart_lines(
    since: float,
    logs: Path,
    monotonic: cabc.Callable[[], float] = time.monotonic,
) -> RestartLines:
    """Gather the restart lines from every log modified since a moment.

    Parameters
    ----------
    since : float
        Oldest modification time, as epoch seconds.
    logs : Path
        Lody's log directory.
    monotonic : collections.abc.Callable[[], float]
        The clock that the time cap is measured on.

    Returns
    -------
    RestartLines
        The matching lines, and what was unreadable or beyond a cap. The newest
        files are read first, so a cap loses the oldest.
    """
    try:
        next(logs.iterdir(), None)
    except OSError:
        # A missing directory too: it cannot show that nothing happened.
        return RestartLines("", failed=1)
    found = activity_api.scan_logs(since, logs)
    scan = _Pass(BYTE_CAP, monotonic() + TIME_CAP_SECONDS, monotonic)
    read, failed, newest = 0, found.unreadable, -math.inf
    for path in sorted(found.paths, key=_modified, reverse=True):
        if scan.is_spent:
            break
        unread = scan.bytes_left
        try:
            _scan_file(path, scan)
        except archive_api.ARCHIVE_ERRORS:
            failed += 1
            # What was read before the failure still says what it says.
            if scan.bytes_left == unread:
                continue
        else:
            read += 1
        newest = max(newest, _modified(path))
    return RestartLines("\n".join(scan.kept), read, failed, scan.is_spent, newest)
