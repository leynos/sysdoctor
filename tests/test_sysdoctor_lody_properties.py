"""Check the invariants of Lody worker resolution and log attribution.

The example tests in ``test_sysdoctor_lody_runner`` stay as readable contract
cases; these properties cover the ranges the contract names.
"""

import datetime as dt
import itertools
import os
import tempfile
from pathlib import Path
from unittest import mock

from hypothesis import given
from hypothesis import strategies as st
from test_sysdoctor_lody_runner import (
    BOOT,
    RUNNER_ARGV,
    RUNNER_PID,
    WORKER_ARGV,
    _process,
)

import sysdoctor.lody as lody_api
import sysdoctor.lody_logs as logs_api
import sysdoctor.lody_worker as worker_api
import sysdoctor.log_stamps as stamps_api

BASE_MS = 1_700_000_000_000
READING = (
    "{stamp} [WARN] [event-loop] lody start timer lag detected: fired 9000ms late "
    "(threshold=5000ms interval=1000ms elapsed=10000ms cpu=1ms cpuRatio=0.10 "
    "rss=6291MiB heapUsed=868MiB heapLimit=4144MiB heapUsedPct=20.9 "
    "external={external}MiB arrayBuffers=1MiB)"
)
COMMAND_NAMES = st.text(
    alphabet=st.characters(blacklist_characters="\0\n\r", blacklist_categories=("Cs",)),
    max_size=24,
)
BOOLEANS = st.sampled_from([True, False])


def _stamp(millis: int) -> str:
    """Render epoch milliseconds the way Lody's file logger does."""
    moment = dt.datetime.fromtimestamp(millis / 1000, dt.UTC)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


@given(
    offsets=st.lists(st.integers(0, 10_000_000), max_size=25),
    junk=st.lists(st.sampled_from(["", "noise", "[INFO] started"]), max_size=5),
    since_offset=st.integers(0, 10_000_000),
)
def test_log_attribution_drops_every_reading_before_the_start(
    offsets: list[int], junk: list[str], since_offset: int
) -> None:
    """Keep exactly the readings at or after the start, oldest first."""
    since = (BASE_MS + since_offset + 0.5) / 1000
    lines = [
        READING.format(stamp=_stamp(BASE_MS + offset), external=offset)
        for offset in offsets
    ]
    text = "\n".join(itertools.chain(lines, junk))
    readings = lody_api._log_readings(text, since)
    stamps = [stamp for stamp, _ in readings]
    assert all(stamp >= since for stamp in stamps), "an earlier reading leaked"
    assert stamps == sorted(stamps), "readings are oldest first"
    kept = sorted(offset for offset in offsets if offset > since_offset)
    assert [values["external"] for _, values in readings] == kept, (
        "every later reading is kept and none is invented"
    )


@given(
    offsets=st.lists(st.integers(0, 1000), min_size=1, max_size=12),
    data=st.data(),
)
def test_a_reading_exactly_at_the_start_belongs_to_the_worker(
    offsets: list[int], data: st.DataObject
) -> None:
    """Keep a reading stamped at the worker's own start time."""
    lines = [
        READING.format(stamp=_stamp(BASE_MS + offset * 1000), external=offset)
        for offset in offsets
    ]
    pivot = data.draw(st.sampled_from(lines))
    since = stamps_api.line_timestamp(pivot)
    assert since is not None, "every generated reading carries a timestamp"
    readings = lody_api._log_readings("\n".join(lines), since)
    pivot_external = int(pivot.split("external=")[1].split("MiB")[0])
    kept = sorted(offset for offset in offsets if offset >= pivot_external)
    assert [values["external"] for _, values in readings] == kept, (
        "the boundary reading is kept and earlier ones are dropped"
    )


def _table(root: Path, children: list[tuple[bool, bool]]) -> list[str]:
    """Build a runner and children; return the PIDs of the genuine workers."""
    root.mkdir(exist_ok=True)
    _process(root, RUNNER_PID, RUNNER_ARGV)
    workers = []
    for index, (is_child, is_start) in enumerate(children):
        pid = str(300 + index)
        argv = WORKER_ARGV if is_start else ["node", "lody", "serve"]
        _process(root, pid, argv, (RUNNER_PID if is_child else "1", 0))
        if is_child and is_start:
            workers.append(pid)
    return workers


@given(children=st.lists(st.tuples(BOOLEANS, BOOLEANS), max_size=8))
def test_a_worker_resolves_only_when_exactly_one_child_matches(
    children: list[tuple[bool, bool]],
) -> None:
    """Resolve a PID for exactly one match; otherwise say why none resolved."""
    with tempfile.TemporaryDirectory() as raw:
        workers = _table(Path(raw) / "proc", children)
        worker = worker_api.resolve_worker(RUNNER_PID, Path(raw) / "proc")
    if len(workers) == 1:
        assert worker.pid == workers[0], "the single matching child is the worker"
    else:
        assert worker.pid is None, "zero or several matches resolve nothing"
        assert worker.reason, "an unresolved worker explains itself"


@given(
    children=st.lists(st.tuples(BOOLEANS, BOOLEANS), max_size=8),
    limit=st.integers(0, 12),
)
def test_the_process_scan_never_examines_more_than_the_limit(
    children: list[tuple[bool, bool]], limit: int
) -> None:
    """Examine at most ``SCAN_LIMIT`` entries, matching or not, and say if cut."""
    examined = []
    real = worker_api._classify

    def counting(pid: str, runner: str, proc_root: Path) -> bool | None:
        """Record every entry the scan looks at, then classify it normally."""
        examined.append(pid)
        return real(pid, runner, proc_root)

    with tempfile.TemporaryDirectory() as raw:
        workers = _table(Path(raw) / "proc", children)
        entries = len(children) + 1
        with (
            mock.patch.object(worker_api, "SCAN_LIMIT", limit),
            mock.patch.object(worker_api, "_classify", counting),
        ):
            scan = worker_api._children(RUNNER_PID, Path(raw) / "proc")
    assert len(examined) == min(limit, entries), "the bound caps every entry looked at"
    assert set(scan.workers) <= set(workers), "nothing but real workers match"
    assert scan.truncated == (entries > limit), "a cut scan says so"
    if not scan.truncated:
        assert sorted(scan.workers) == workers, "an uncut scan finds them all"


@given(
    name=COMMAND_NAMES,
    parent=st.integers(1, 4_000_000),
    ticks=st.integers(0, 10**9),
)
def test_stat_fields_are_counted_from_the_last_parenthesis(
    name: str, parent: int, ticks: int
) -> None:
    """Parse parent and start time for any command name, parentheses included."""
    fields = ["S", str(parent), *["0"] * 17, str(ticks)]
    with tempfile.TemporaryDirectory() as raw:
        proc = Path(raw)
        (proc / "7").mkdir()
        (proc / "7" / "stat").write_text(f"7 ({name}) {' '.join(fields)} 0 0\n")
        (proc / "stat").write_text(f"btime {BOOT}\n")
        started = worker_api.start_time("7", proc)
        parsed = worker_api._parent_of((proc / "7" / "stat").read_text())
    assert parsed == str(parent), "the parent is the field after the state"
    expected = BOOT + ticks / os.sysconf("SC_CLK_TCK")
    assert started == expected, "start ticks come from the same field count"


@given(
    lines=st.lists(st.integers(0, 1000), min_size=1, max_size=6),
    nuls=st.lists(st.tuples(st.floats(0, 1), st.integers(1, 4)), max_size=12),
)
def test_nul_bytes_never_change_log_attribution(
    lines: list[int], nuls: list[tuple[float, int]]
) -> None:
    """Attribute the same readings as the NUL-stripped text, wherever NULs fall.

    The contract is that ``log_text`` removes every NUL before parsing, so
    padding inside the ``[event-loop]`` marker, inside a timestamp or between
    lines yields exactly the readings of the clean content.
    """
    clean = "\n".join(
        READING.format(stamp=_stamp(BASE_MS + index * 1000), external=value)
        for index, value in enumerate(lines)
    )
    dirty = clean
    for fraction, count in sorted(nuls, reverse=True):
        position = int(fraction * len(dirty))
        dirty = dirty[:position] + "\0" * count + dirty[position:]
    with tempfile.TemporaryDirectory() as raw:
        logs = Path(raw) / ".lody" / "logs"
        logs.mkdir(parents=True)
        (logs / "2026-12-03.log").write_bytes(dirty.encode())
        with mock.patch.object(Path, "home", return_value=Path(raw)):
            text = logs_api.log_text(0.0).text
    assert "\0" not in text, "no NUL survives the read"
    since = (BASE_MS - 1) / 1000
    assert lody_api._log_readings(text, since) == lody_api._log_readings(
        clean, since
    ), "attribution matches the clean content"
