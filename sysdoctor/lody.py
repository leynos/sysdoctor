"""Measure the Lody daemon's memory for the ``sysdoctor`` dashboard.

The module reads the daemon's address-space map for its WebAssembly heaps and
the daemon's own ``[event-loop]`` readings. A unit whose ``MainPID`` is Lody's
``daemon-runner`` supervisor is resolved by ``sysdoctor.lody_worker`` to its
``lody start`` child; the child is measured and its readings come from
``~/.lody/logs``, filtered to the child's start time, because the runner keeps
the worker's output out of the journal. A directly launched worker uses a
bounded journal probe. It reports what it can measure and marks the rest
unavailable; it never infers a size from a peak.
"""

import datetime as dt
import json
import operator
import re
import time
from pathlib import Path

import sysdoctor.command as command_api
import sysdoctor.lody_logs as logs_api
import sysdoctor.lody_report as report_api
import sysdoctor.lody_wasm as wasm_api
import sysdoctor.lody_worker as worker_api
import sysdoctor.log_stamps as stamps_api

LODY_WARN_MIB = 3584
LODY_READING = re.compile(
    r"\[event-loop\] .*fired (?P<lag>\d+)ms late .*rss=(?P<rss>\d+)MiB "
    r"heapUsed=(?P<heap>\d+)MiB heapLimit=(?P<limit>\d+)MiB .*"
    r"external=(?P<external>\d+)MiB arrayBuffers=(?P<buffers>\d+)MiB"
)


def _lody_readings(output: str) -> list[tuple[float, dict[str, int]]]:
    """Extract numeric readings, never retaining other journal text.

    Parameters
    ----------
    output : str
        JSON journal records from the Lody daemon's event-loop probe.

    Returns
    -------
    list[tuple[float, dict[str, int]]]
        Epoch seconds and parsed fields, oldest first. journalctl can print
        ``--grep -n`` matches newest first, so its output order is not used.
    """
    readings = []
    for line in output.splitlines():
        try:
            record = json.loads(line)
            match = LODY_READING.search(record["MESSAGE"])
            stamp = int(record["__REALTIME_TIMESTAMP"]) / 1e6
        except ValueError, KeyError, TypeError:
            continue
        if match:
            values = {name: int(value) for name, value in match.groupdict().items()}
            readings.append((stamp, values))
    return sorted(readings, key=operator.itemgetter(0))


def _peak_external(readings: list[tuple[float, dict[str, int]]]) -> int:
    """Return the highest non-ArrayBuffer external figure, or zero.

    Returns
    -------
    int
        The peak in MiB over all readings.
    """
    return max(
        (values["external"] - values["buffers"] for _, values in readings),
        default=0,
    )


def _measured(
    wasm: wasm_api.WasmMap, readings: list[tuple[float, dict[str, int]]]
) -> str:
    """Render any near-limit warning and what the address-space map showed.

    Returns
    -------
    str
        The text that leads a Lody memory row: the measured heap, or why the
        map could not be read. Empty when a readable map shows no reservation
        and nothing is near the limit.
    """
    size = wasm.sizes[0] if wasm.sizes else _peak_external(readings)
    warning = (
        f"WARNING: near the 4 GiB WASM limit (warns at {LODY_WARN_MIB} MiB); "
        if size >= LODY_WARN_MIB
        else ""
    )
    note = wasm_api.describe(wasm)
    return f"{warning}{note}; " if note else warning


def _lody_memory_row(
    wasm: wasm_api.WasmMap,
    readings: list[tuple[float, dict[str, int]]],
    *,
    failed: bool,
    observed_at: float,
) -> str:
    """Render map and journal measurements without probing the host.

    Parameters
    ----------
    wasm : wasm_api.WasmMap
        The observation of the process's address-space map.
    readings : list[tuple[float, dict[str, int]]]
        Event-loop readings, oldest first.
    failed : bool
        Whether the journal probe failed rather than returning no matches.
    observed_at : float
        Time the row was rendered, used for the reading's age.

    Returns
    -------
    str
        The measured memory, the latest reading, and any warning.
    """
    peak = _peak_external(readings)
    measured = _measured(wasm, readings)
    if failed:
        return f"{measured}Unavailable: Lody journal probe failed"
    if not readings:
        return (
            f"{measured}No [event-loop] reading from this daemon yet; "
            "Lody logs them only when its event loop lags"
        )
    stamp, latest = readings[-1]
    moment = dt.datetime.fromtimestamp(stamp, dt.UTC).astimezone()
    age = max(0.0, observed_at - stamp) / 60
    return (
        f"{measured}non-ArrayBuffer external "
        f"{latest['external'] - latest['buffers']} MiB "
        f"(peak {peak}); RSS {latest['rss']} MiB; "
        f"V8 heap {latest['heap']}/{latest['limit']} MiB; "
        f"external {latest['external']} MiB, ArrayBuffers {latest['buffers']} MiB; "
        f"lag {latest['lag'] / 1000:.1f}s; latest of {len(readings)} readings at "
        f"{moment.isoformat(timespec='seconds')} ({age:.0f}m ago)"
    )


def _log_readings(text: str, since: float) -> list[tuple[float, dict[str, int]]]:
    """Extract ``[event-loop]`` readings from Lody log lines, oldest first.

    Parameters
    ----------
    text : str
        Lines from Lody's own log files, each starting with an ISO timestamp.
    since : float
        Epoch seconds before which a reading belongs to an earlier worker.

    Returns
    -------
    list[tuple[float, dict[str, int]]]
        Epoch seconds and parsed fields, dropping other lines and any reading
        older than ``since``.
    """
    readings = []
    for line in text.splitlines():
        stamp = stamps_api.line_timestamp(line)
        if stamp is None or stamp < since:
            continue
        if match := LODY_READING.search(line):
            values = {name: int(value) for name, value in match.groupdict().items()}
            readings.append((stamp, values))
    return sorted(readings, key=operator.itemgetter(0))


def _runner_row(worker: worker_api.Worker, proc_root: Path) -> str:
    """Render a runner-supervised worker, reading its own log file lines.

    The runner pipes the worker's console output instead of forwarding it to
    the journal, so the journal holds none of the worker's ``[event-loop]``
    lines. Lody's log files do, but they span every worker the runner has
    started; only lines after this worker's start time are attributed to it.

    Returns
    -------
    str
        The worker's PIDs, its WASM heap and its attributed log readings.
    """
    pid = str(worker.pid)
    wasm = wasm_api.read_map(pid, proc_root)
    started = worker_api.start_time(pid, proc_root)
    prefix = f"worker PID {pid} under runner PID {worker.runner}; "
    if started is None:
        return (
            f"{prefix}{_measured(wasm, [])}Unavailable: cannot date the Lody "
            "worker, so its log readings are not used"
        )
    logs = logs_api.log_text(started)
    if worker_api.is_replaced(worker, started, proc_root):
        return (
            f"{prefix}{_measured(wasm, [])}Unavailable: the Lody worker was "
            "replaced while its logs were read, so its readings are not used"
        )
    if logs.failed and not logs.read:
        return f"{prefix}{_measured(wasm, [])}Unavailable: Lody logs could not be read"
    readings = _log_readings(logs.text, started)
    if logs.truncated and not readings:
        row = f"{_measured(wasm, [])}{logs_api.cut_off_quiet(logs)}"
    else:
        row = _lody_memory_row(
            wasm, readings, failed=False, observed_at=time.time() if readings else 0.0
        )
    return f"{prefix}{row}{logs_api.gaps_suffix(logs, has_readings=bool(readings))}"


def _journal_row(pid: str, timeout: float, proc_root: Path) -> str:
    """Render a directly launched daemon from its map and journal records.

    Returns
    -------
    str
        The daemon's WASM heap and its journal readings.
    """
    wasm = wasm_api.read_map(pid, proc_root)
    code, output, complained = command_api.run_probe(
        [
            "journalctl",
            "--user",
            command_api.LODY_JOURNAL_MARKER,
            f"_PID={pid}",
            *command_api.LODY_JOURNAL_TAIL,
        ],
        timeout,
    )
    # Filter in journalctl, so a busy daemon's other output cannot push its
    # readings out of the line limit. journalctl exits 1 both when --grep
    # matches nothing and on a real error; only the error writes to stderr.
    # Reporting a failure as "no reading" would let a broken probe look like
    # a quiet daemon.
    empty = command_api.silent_empty(code, output, complained=complained)
    failed = command_api.probe_failed(code, complained=complained, empty=empty)
    readings = _lody_readings(output) if code == 0 else []
    return _lody_memory_row(
        wasm,
        readings,
        failed=failed,
        observed_at=time.time() if readings else 0.0,
    )


def lody_memory(
    unit: dict[str, str],
    timeout: float,
    proc_root: Path = Path("/proc"),
) -> str:
    """Report the daemon's WASM memory and its ``[event-loop]`` log readings.

    Parameters
    ----------
    unit : dict[str, str]
        The Lody service properties, which identify the current main process.
        That is the worker itself, or Lody's ``daemon-runner`` supervisor, whose
        single ``lody start`` child is then measured instead.
    timeout : float
        Journal probe budget in seconds.
    proc_root : Path
        Directory containing the process's address-space map.

    Returns
    -------
    str
        The current WASM size, measured from the address-space map, followed
        by the latest log reading and its age. Lody logs these only when its
        event loop lags, so a reading can be old. Non-ArrayBuffer external
        memory stands in for the WASM size when the map shows none, or when the
        map cannot be read, which the row then says. WASM memory never shrinks, so
        its current size is also its high-water mark.
    """
    pid = unit.get("MainPID", "")
    if unit.get("ActiveState") != "active":
        return "Unavailable: Lody is not running"
    if not pid.isdigit() or pid == "0":
        return "Unavailable: Lody is not running"
    worker = worker_api.resolve_worker(pid, proc_root)
    if worker.pid is None:
        return f"Unavailable: {report_api.worker_words(worker.reason)}"
    if worker.runner is not None:
        return _runner_row(worker, proc_root)
    return _journal_row(pid, timeout, proc_root)
