"""Hold the scan's line reassembly to its contract for any layout of bytes.

Lody's logs can hold runs of NUL bytes and very long lines. Each line yielded is
the source line, its newline included, with the NUL bytes removed and then cut
to ``LINE_CAP``, however the reads divide it.
"""

import itertools
import math
import typing as typ

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

import sysdoctor.lody_restart_scan as scan_api

if typ.TYPE_CHECKING:
    import collections.abc as cabc

# Runs of each kind, so that lines and NUL runs outgrow the small caps drawn.
_RUNS = st.tuples(
    st.sampled_from([b"a", b"b", b"\r", b"\n", b"\0"]), st.integers(1, 12)
)
_DATA = st.lists(_RUNS, max_size=12).map(
    lambda runs: b"".join(byte * count for byte, count in runs)
)
_CAPS = st.integers(1, 9)
# The most that each read returns, over and over, to move the chunk edges.
_SIZES = st.lists(st.integers(1, 9), min_size=1, max_size=5)


class _ShortReads:
    """A binary stream whose lines arrive in pieces of the given sizes."""

    def __init__(self, data: bytes, sizes: list[int]) -> None:
        """Hold the bytes and repeat the sizes for ever."""
        self.data = data
        self.sizes = itertools.cycle(sizes)

    def readline(self, limit: int) -> bytes:
        """Return up to the next size of the current line."""
        piece = self.data[: min(limit, next(self.sizes))]
        head, newline, _ = piece.partition(b"\n")
        piece = head + newline
        self.data = self.data[len(piece) :]
        return piece


def _expected(data: bytes, cap: int) -> list[bytes]:
    """Split at newlines, drop the NUL bytes, then cut each line."""
    *whole, last = data.split(b"\n")
    lines = [line + b"\n" for line in whole] + [last]
    return [line.replace(b"\0", b"")[:cap] for line in lines]


def _check(
    lines: cabc.Callable[[typ.IO[bytes], scan_api._Pass], cabc.Iterable[bytes]],
) -> None:
    """Require ``lines`` to keep the contract for any bytes and chunk edges."""

    # No deadline: pure reassembly, and a loaded runner can stall any example.
    @settings(deadline=None, database=None, max_examples=300)
    @given(data=_DATA, cap=_CAPS, sizes=_SIZES)
    def check(data: bytes, cap: int, sizes: list[int]) -> None:
        """Read one stream to its end under a small cap."""
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(scan_api, "LINE_CAP", cap)
            scan = scan_api._Pass(10**9, math.inf, lambda: 0.0)
            stream = typ.cast("typ.IO[bytes]", _ShortReads(data, sizes))
            found = list(lines(stream, scan))
        assert found == _expected(data, cap), "the source lines, without NULs, cut"

    check()


def test_any_layout_of_bytes_yields_the_source_lines() -> None:
    """Neither NUL runs nor long lines nor chunk edges change a line's start."""
    _check(scan_api._lines)


def _cut_before_removing_nuls(
    stream: typ.IO[bytes], _scan: scan_api._Pass
) -> cabc.Iterator[bytes]:
    """Spend the cap on NUL bytes, which loses a line behind a torn write.

    Yields
    ------
    bytes
        What is left of each line's first ``LINE_CAP`` bytes.
    """
    line, used = b"", 0
    while chunk := stream.readline(scan_api.LINE_CAP):
        line += chunk[: max(0, scan_api.LINE_CAP - used)].replace(b"\0", b"")
        used += len(chunk)
        if chunk.endswith(b"\n"):
            yield line
            line, used = b"", 0
    yield line


def test_the_property_catches_a_cap_spent_on_nuls() -> None:
    """Plant the fault the order of the two steps exists to prevent."""
    with pytest.raises(AssertionError, match="without NULs"):
        _check(_cut_before_removing_nuls)
