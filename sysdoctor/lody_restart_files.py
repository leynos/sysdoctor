"""Find the day's Lody logs and read them as bounded lines.

Lody's logs can be plain or gzip archives, can hold very long lines, and can
hold runs of NUL bytes after a torn write. This module lists and decodes them;
whether to carry on is asked of the caller's caps.
"""

import dataclasses
import gzip
import os
import typing as typ
from pathlib import Path

import sysdoctor.activity as activity_api

if typ.TYPE_CHECKING:
    import collections.abc as cabc

# The bytes kept of one line, and the directory entries looked at in one pass.
LINE_CAP = 64 * 1024
CANDIDATE_CAP = 10_000


@dataclasses.dataclass(frozen=True, slots=True)
class Found:
    """The logs to read, newest first, and what the listing could not see.

    ``logs`` pairs each log's modification time with its path. ``unreadable``
    counts logs that could not be dated, and ``truncated`` says that the
    listing stopped before it had seen every entry.
    """

    logs: tuple[tuple[float, Path], ...]
    unreadable: int = 0
    truncated: bool = False


def log_directory() -> Path:
    """Name the directory that Lody writes its logs to.

    Returns
    -------
    Path
        ``.lody/logs`` in the caller's home.
    """
    return Path.home() / ".lody/logs"


def find(directory: Path, since: float, in_time: cabc.Callable[[], bool]) -> Found:
    """List the logs modified since a moment, within the pass's budget.

    Parameters
    ----------
    directory : Path
        Lody's log directory.
    since : float
        Oldest modification time, as epoch seconds.
    in_time : collections.abc.Callable[[], bool]
        Asked before each entry; ``False`` stops the listing.

    Returns
    -------
    Found
        At most ``CANDIDATE_CAP`` logs, newest first. An ``OSError`` from the
        directory itself is raised.
    """
    logs = []
    unreadable, truncated = 0, False
    with os.scandir(directory) as entries:
        for count, entry in enumerate(entries):
            if count >= CANDIDATE_CAP or not in_time():
                truncated = True
                break
            if not activity_api.ACTIVITY_LOG_NAME.fullmatch(entry.name):
                continue
            try:
                modified = entry.stat().st_mtime
            except OSError:
                unreadable += 1
                continue
            if modified >= since:
                logs.append((modified, Path(entry.path)))
    return Found(tuple(sorted(logs, reverse=True)), unreadable, truncated)


def read_lines(
    stream: typ.IO[bytes], allows: cabc.Callable[[int], bool]
) -> cabc.Iterator[bytes]:
    """Read lines of bounded length, without the NUL bytes Lody's logs can hold.

    A long line, or a run of NUL bytes before one, is read in pieces, so that
    memory stays bounded and the line's start survives.

    Parameters
    ----------
    stream : typing.IO[bytes]
        One open log.
    allows : collections.abc.Callable[[int], bool]
        Charged with the size of each piece; ``False`` stops the read.

    Yields
    ------
    bytes
        Each line, its newline included, with the NUL bytes removed and then
        cut to ``LINE_CAP``; and whatever follows the last newline, which may
        be nothing. NUL bytes do not count towards the cap.
    """
    line = b""
    while chunk := stream.readline(LINE_CAP):
        if not allows(len(chunk)):
            return
        line += chunk.replace(b"\0", b"")[: LINE_CAP - len(line)]
        if chunk.endswith(b"\n"):
            yield line
            line = b""
    yield line


def file_lines(path: Path, allows: cabc.Callable[[int], bool]) -> cabc.Iterator[bytes]:
    """Read one log or gzip archive as bounded lines.

    Parameters
    ----------
    path : Path
        A plain log or a ``.gz`` archive.
    allows : collections.abc.Callable[[int], bool]
        Charged with the size of each piece; ``False`` stops the read.

    Yields
    ------
    bytes
        What ``read_lines`` yields for the file.
    """
    opener = gzip.open if path.suffix == ".gz" else Path.open
    with opener(path, "rb") as stream:
        yield from read_lines(typ.cast("typ.IO[bytes]", stream), allows)
