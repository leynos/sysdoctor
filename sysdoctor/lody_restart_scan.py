"""Keep the lines of the day's Lody logs that record restarts, within caps.

A busy day's log is far larger than the budget the other Lody rows read, and a
restart early in the day would fall outside it. This pass reads every log of
the day line by line and keeps only the lines ``lody_log_lines`` understands, so
it holds little memory. It stops at a byte, time or line cap, and says so.
``lody_restart_files`` finds and decodes the logs.
"""

import dataclasses
import math
import time
import typing as typ

import sysdoctor.lody_archive as archive_api
import sysdoctor.lody_log_lines as lines_api
import sysdoctor.lody_restart_files as files_api

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

# Decompressed bytes and seconds allowed for one pass over the day.
BYTE_CAP = 256 * 1024**2
TIME_CAP_SECONDS = 10.0
# The matching lines kept from one pass.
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

    def in_time(self) -> bool:
        """Check the time cap alone, which also bounds the listing.

        Returns
        -------
        bool
            Whether the deadline has not passed.
        """
        self.is_spent = self.is_spent or self.monotonic() > self.deadline
        return not self.is_spent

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
        The clock that the time cap is measured on, from before the listing.

    Returns
    -------
    RestartLines
        The matching lines, and what was unreadable or beyond a cap. The newest
        files are read first, so a cap loses the oldest.
    """
    scan = _Pass(BYTE_CAP, monotonic() + TIME_CAP_SECONDS, monotonic)
    try:
        found = files_api.find(logs, since, scan.in_time)
    except OSError:
        # A missing directory too: it cannot show that nothing happened.
        return RestartLines("", failed=1)
    read, failed, newest = 0, found.unreadable, -math.inf
    for modified, path in found.logs:
        if not scan.allows(0):
            break
        unread = scan.bytes_left
        try:
            for line in files_api.file_lines(path, scan.allows):
                scan.keep(line)
        except archive_api.ARCHIVE_ERRORS:
            failed += 1
            # What was read before the failure still says what it says.
            if scan.bytes_left == unread:
                continue
        else:
            read += 1
        newest = max(newest, modified)
    is_cut = scan.is_spent or found.truncated
    return RestartLines("\n".join(scan.kept), read, failed, is_cut, newest)
