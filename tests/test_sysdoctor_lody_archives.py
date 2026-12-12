"""Check how Lody's rotated ``.log.gz`` archives feed the supervised row.

Lody rotates the day's log mid-day into ``<date>.log.gz`` and keeps writing
``<date>.log.1``, so a worker's readings after its start can live only in an
archive. The archive tail is read under a size and count budget, and an archive
that cannot be read is a partial read, never a quiet worker.
"""

import dataclasses
import gzip
import tempfile
from pathlib import Path
from unittest import mock

import pytest
from hypothesis import given
from hypothesis import strategies as st
from test_sysdoctor_lody_procfs import _assert_logs_unavailable
from test_sysdoctor_lody_runner import (
    UNIT,
    _forbid_journal,
    _log_line,
    _logs,
    _tree,
    _wasm,
)

import sysdoctor.lody as lody_api
import sysdoctor.lody_logs as logs_api

WORKER_START_AGE = 600.0
FILLER = "2026-12-04T00:00:00.000Z [INFO] filler line " + "x" * 80
QUIET = "No [event-loop] reading from this daemon yet"
CUT_OFF = "earlier content was not scanned"
CUT_QUIET = f"No [event-loop] reading in the newest 1 MiB of Lody's logs; {CUT_OFF}"
ONE_MIB = 1024**2
BIG_STORE = [FILLER] * 20_000
# The two read paths and the budget each one applies, for cut-off tests.
KINDS = pytest.mark.parametrize(
    ("name", "budget"),
    [
        ("2026-12-03.log.gz", "archive_api.TAIL_BYTES"),
        ("2026-12-04.log", "activity_api.LOG_BUDGET"),
    ],
    ids=["archive", "plain"],
)


@dataclasses.dataclass(slots=True)
class Scene:
    """A supervised tree whose Lody logs the test fills in."""

    proc: Path
    logs: Path
    patch: pytest.MonkeyPatch

    def write(self, name: str, *lines: str) -> None:
        """Write a log, gzipped when the name says it is an archive."""
        body = ("\n".join(lines) + "\n").encode()
        data = gzip.compress(body) if name.endswith(".gz") else body
        (self.logs / name).write_bytes(data)

    def limit(self, dotted: str, value: int) -> None:
        """Lower a read budget or cap on the log-reading module."""
        owner, _, attribute = dotted.rpartition(".")
        module = logs_api
        for part in owner.split("."):
            module = getattr(module, part)
        self.patch.setattr(module, attribute, value)

    def row(self) -> str:
        """Render the supervised Lody memory row."""
        return lody_api.lody_memory(UNIT, 3, self.proc)


@pytest.fixture
def scene(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Scene:
    """Build the supervised tree with a quiet live log in a fresh log directory."""
    proc = _tree(tmp_path)
    _wasm(proc, "200", 1024)
    _logs(tmp_path, monkeypatch, "2026-12-04T00:00:00.000Z [INFO] live log")
    _forbid_journal(monkeypatch)
    return Scene(proc, tmp_path / ".lody" / "logs", monkeypatch)


def _assert_partial(row: str, failed: int, total: int) -> None:
    """Assert the row discloses how many of the logs could not be read."""
    note = f"Partial: {failed} of {total} Lody logs could not be read"
    assert note in row, "the unreadable logs are disclosed"


def test_readings_only_in_the_rotated_archive_are_attributed(scene: Scene) -> None:
    """Attribute readings that sit only in the rotated ``<date>.log.gz``."""
    scene.write(
        "2026-12-03.log.gz",
        _log_line(WORKER_START_AGE + 3600, external=9000, buffers=0),
        _log_line(120),
    )
    row = scene.row()
    assert QUIET not in row, "the archive's reading is found"
    assert "latest of 1 readings" in row, "only the post-start reading counts"
    assert "non-ArrayBuffer external 2500 MiB" in row, "its figures are parsed"


def test_only_the_newest_tail_of_a_large_archive_is_read(scene: Scene) -> None:
    """Keep the end of the decompressed stream, not its start."""
    scene.write(
        "2026-12-03.log.gz",
        _log_line(300, external=5000, buffers=0),
        *[FILLER] * 400,
        _log_line(60, external=3000, buffers=500),
    )
    scene.limit("archive_api.TAIL_BYTES", 8192)
    row = scene.row()
    assert "latest of 1 readings" in row, "the early reading is cut off"
    assert "non-ArrayBuffer external 2500 MiB" in row, "the newest reading is kept"


def test_an_archive_over_the_size_cap_is_a_failed_read(scene: Scene) -> None:
    """Refuse to decompress past the cap and say the logs were not read."""
    (scene.logs / "2026-12-03.log").unlink()
    scene.write("2026-12-03.log.gz", _log_line(60), "x" * 100_000)
    scene.limit("archive_api.DECOMPRESSED_CAP", 50_000)
    _assert_logs_unavailable(scene.row())


def test_corrupt_and_truncated_archives_are_partial_reads(scene: Scene) -> None:
    """Keep the live log's reading and flag the archives that failed."""
    scene.write("2026-12-04.log", _log_line(60))
    (scene.logs / "2026-12-02.log.gz").write_bytes(b"\x1f\x8b not a real archive")
    whole = gzip.compress((_log_line(90) + "\n" * 5000).encode())
    (scene.logs / "2026-12-03.log.gz").write_bytes(whole[: len(whole) // 2])
    row = scene.row()
    assert "latest of 1 readings" in row, "the readable log is kept"
    _assert_partial(row, 2, 4)


def test_archives_beyond_the_count_cap_are_a_partial_read(scene: Scene) -> None:
    """Read the newest archives first and disclose the ones left out."""
    scene.write("2026-12-02.log.gz", _log_line(300, external=9000, buffers=0))
    scene.write("2026-12-03.log.gz", _log_line(60))
    scene.limit("archive_api.MAX_ARCHIVES", 1)
    row = scene.row()
    assert "non-ArrayBuffer external 2500 MiB" in row, "the newest archive is read"
    _assert_partial(row, 1, 3)


@KINDS
def test_a_cut_off_log_with_no_surviving_reading_is_not_quiet(
    scene: Scene, name: str, budget: str
) -> None:
    """Say what was not scanned when the only reading fell outside the tail."""
    scene.write(name, _log_line(300), *BIG_STORE)
    scene.limit(budget, ONE_MIB)
    row = scene.row()
    assert QUIET not in row, "a cut scan is not quiet"
    assert CUT_QUIET in row, "the cut-off is stated instead"
    assert "could not be read" not in row, "discarded content is not a failed read"


@KINDS
def test_a_retained_reading_is_shown_with_an_incomplete_scan_note(
    scene: Scene, name: str, budget: str
) -> None:
    """Keep the surviving reading visible and say that earlier content was cut."""
    scene.write(
        name, _log_line(300, external=9000, buffers=0), *BIG_STORE, _log_line(60)
    )
    scene.limit(budget, ONE_MIB)
    row = scene.row()
    assert "latest of 1 readings" in row, "the retained reading is shown"
    assert f"Incomplete scan: {CUT_OFF} beyond the newest 1 MiB" in row, "and noted"


@KINDS
def test_complete_quiet_logs_stay_quiet(scene: Scene, name: str, budget: str) -> None:
    """Do not claim a cut-off when the whole log was scanned."""
    scene.write(name, "2026-12-04T00:00:00.000Z [INFO] hello")
    scene.limit(budget, ONE_MIB)
    row = scene.row()
    assert QUIET in row, "still quiet"
    assert CUT_OFF not in row, "nothing was discarded"


@given(
    data=st.binary(max_size=2_000),
    keep_offset=st.integers(-2_000, 3),
    read_size=st.integers(1, 64),
)
def test_the_archive_tail_is_the_end_of_the_stream(
    data: bytes, keep_offset: int, read_size: int
) -> None:
    """Return the last ``keep`` bytes across many reads, flagging any cut.

    ``keep`` ranges from far below the data size to just above it, so tails
    exactly at the limit and over it both occur, and the small read size makes
    the stream cross many read chunks.
    """
    keep = max(1, len(data) + keep_offset)
    with tempfile.TemporaryDirectory() as raw:
        path = Path(raw) / "2026-12-03.log.gz"
        path.write_bytes(gzip.compress(data))
        with mock.patch.object(logs_api.archive_api, "READ_SIZE", read_size):
            tail = logs_api.archive_api.gzip_tail(path, keep=keep, cap=1 << 30)
    assert tail.text == data[-keep:].decode(errors="replace"), "newest bytes survive"
    assert tail.truncated == (len(data) > keep), "a cut is flagged, an exact fit is not"
