"""Read the newest tail of one of Lody's rotated ``.log.gz`` archives.

Lody rotates a day's log mid-day into ``<date>.log.gz`` and keeps writing a new
file, so a worker's recent ``[event-loop]`` readings can live only in an
archive. A gzip stream can only be read from its start, so the tail is kept
while streaming, under a decompressed-size cap and a bounded memory budget. An
archive that cannot be read to its end is an error, never an empty result.
"""

import dataclasses
import gzip
import typing as typ
import zlib

if typ.TYPE_CHECKING:
    from pathlib import Path

# The newest bytes kept from one archive, matching the live-log read budget.
TAIL_BYTES = 8 * 1024**2
# Decompression stops here, so a hostile or runaway archive cannot stall the row.
DECOMPRESSED_CAP = 128 * 1024**2
# Archives considered per read, newest first; the caller reports the rest.
MAX_ARCHIVES = 4
READ_SIZE = 1024**2
# What a damaged archive can raise while it is streamed.
ARCHIVE_ERRORS = (OSError, EOFError, zlib.error)


class ArchiveTooLargeError(OSError):
    """The archive decompresses past ``DECOMPRESSED_CAP``."""


@dataclasses.dataclass(frozen=True, slots=True)
class ArchiveTail:
    """The newest part of an archive and whether older content was dropped."""

    text: str
    truncated: bool


def gzip_tail(
    path: Path, *, keep: int | None = None, cap: int | None = None
) -> ArchiveTail:
    """Stream an archive and return the last bytes of its decompressed text.

    Parameters
    ----------
    path : Path
        The gzip archive.
    keep : int | None
        Newest bytes to retain; ``TAIL_BYTES`` when omitted.
    cap : int | None
        Decompressed bytes to allow; ``DECOMPRESSED_CAP`` when omitted.

    Returns
    -------
    ArchiveTail
        The decoded tail and whether older content was dropped. Its first line
        may be cut mid-way, which the timestamp parser rejects.

    Raises
    ------
    ArchiveTooLargeError
        When the archive decompresses past the cap. A corrupt or truncated
        archive raises the errors in ``ARCHIVE_ERRORS`` from the gzip reader.
    """
    keep = TAIL_BYTES if keep is None else keep
    cap = DECOMPRESSED_CAP if cap is None else cap
    tail = b""
    total = 0
    with gzip.open(path, "rb") as stream:
        while chunk := stream.read(READ_SIZE):
            total += len(chunk)
            if total > cap:
                message = f"{path.name} decompresses past {cap} bytes"
                raise ArchiveTooLargeError(message)
            tail = (tail + chunk)[-keep:]
    return ArchiveTail(tail.decode(errors="replace"), total > keep)
