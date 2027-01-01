"""Resolve the Lody worker process behind ``lody-daemon.service``.

The unit's main process is Lody's ``daemon-runner`` supervisor, which launches
the worker (``node ... lody start``) as a child and pipes the worker's console
output, so neither the WebAssembly heap nor the worker's log lines belong to
``MainPID``. This module finds the worker robustly and boundedly, and dates it
from procfs so that a caller can attribute log lines to it (reading them is
``sysdoctor.lody_logs``' job). Where the shape cannot be resolved it says so;
it never substitutes another process.
"""

import dataclasses
import itertools
import os
import re
import typing as typ
from pathlib import Path

import sysdoctor.procfs as procfs_api

if typ.TYPE_CHECKING:
    import collections.abc as cabc

RUNNER_ARGUMENT = "daemon-runner"
WORKER_ARGUMENT = "start"
# The scan only runs for a runner and stops at this many process entries, so a
# pathological host cannot stall the dashboard.
SCAN_LIMIT = 100_000
STAT_PARENT_INDEX = 1
# Where the managed daemon installs each release of the CLI, one directory each.
MANAGED_PAYLOADS = (".lody", "daemon-managed", "payloads")
# Indexes count the fields after the command name: state, ppid, ... starttime.
STAT_START_TICKS_INDEX = 19


@dataclasses.dataclass(frozen=True, slots=True)
class CommandLineUnreadable:
    """The main process's command line could not be read."""

    pid: str


@dataclasses.dataclass(frozen=True, slots=True)
class TableUnreadable:
    """The process table could not be listed; ``error`` is the system's text."""

    error: str


@dataclasses.dataclass(frozen=True, slots=True)
class LookupIncomplete:
    """The scan could not see enough to name a worker.

    ``hidden`` counts entries that procfs refused, and ``scan_limit`` is set
    when the scan stopped at that many entries.
    """

    runner: str
    hidden: int = 0
    scan_limit: int | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class SeveralWorkers:
    """The runner has more than one worker process."""

    runner: str
    count: int


@dataclasses.dataclass(frozen=True, slots=True)
class NoWorker:
    """A complete scan found the runner with no worker process."""

    runner: str


type Reason = (
    CommandLineUnreadable
    | TableUnreadable
    | LookupIncomplete
    | SeveralWorkers
    | NoWorker
)


@dataclasses.dataclass(frozen=True, slots=True)
class Worker:
    """The process that holds Lody's WebAssembly heaps.

    ``pid`` is ``None`` when it cannot be named; ``reason`` then says why.
    """

    pid: str | None
    runner: str | None = None
    reason: Reason | None = None

    @property
    def missing(self) -> bool:
        """Whether a complete scan found no worker process.

        Returns
        -------
        bool
            Whether the reason is ``NoWorker``.
        """
        return isinstance(self.reason, NoWorker)


def _read_entry(path: Path) -> str | None:
    """Read one process file, telling a vanished process from a refused read.

    Returns
    -------
    str | None
        The text; an empty string when the process has exited (a normal race
        during a scan); ``None`` when the read was refused or failed.
    """
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError, ProcessLookupError:
        return ""
    except OSError:
        return None


def _parent_of(stat: str) -> str | None:
    """Read the parent PID from the text of a ``stat`` line.

    Returns
    -------
    str | None
        The parent PID, or ``None`` when the line is too short.
    """
    # The command name is parenthesized and may itself contain spaces, so
    # fields are counted from the last closing parenthesis.
    _, _, tail = stat.rpartition(")")
    fields = tail.split()
    return fields[STAT_PARENT_INDEX] if len(fields) > STAT_PARENT_INDEX else None


def _is_lody_cli(script: str) -> bool:
    """Recognize the Lody CLI by the path it is run from.

    Returns
    -------
    bool
        Whether the path is the ``lody`` command, the packaged entry point, or
        a payload that the managed daemon installed.
    """
    parts = Path(script).parts
    if parts[-1:] == ("lody",) or parts[-3:] == ("lody", "dist", "index.js"):
        return True
    return parts[-1:] == ("index.js",) and parts[-5:-2] == MANAGED_PAYLOADS


def _is_worker_argv(argv: list[str]) -> bool:
    """Recognize ``node [flags] <lody> start ...``, the runner's worker launch.

    Returns
    -------
    bool
        Whether the Lody CLI is run with ``start``, whatever follows.
    """
    return any(
        _is_lody_cli(script) and command == WORKER_ARGUMENT
        for script, command in itertools.pairwise(argv)
    )


def _argv_of(raw: str) -> list[str]:
    """Split raw ``cmdline`` text into its arguments.

    Returns
    -------
    list[str]
        The non-empty NUL-separated arguments.
    """
    return [part for part in raw.split("\0") if part]


def _classify(pid: str, runner: str, proc_root: Path) -> bool | None:
    """Decide whether a process entry is a worker launched by the runner.

    Returns
    -------
    bool | None
        Whether it is a child of the runner running ``lody start``; ``None`` when
        procfs refused a read that was needed to decide.
    """
    stat = _read_entry(proc_root / pid / "stat")
    if stat is None:
        return None
    if _parent_of(stat) != runner:
        return False
    cmdline = _read_entry(proc_root / pid / "cmdline")
    return None if cmdline is None else _is_worker_argv(_argv_of(cmdline))


@dataclasses.dataclass(frozen=True, slots=True)
class _Scan:
    """The runner's worker-like children and what the scan could not see."""

    workers: list[str]
    unreadable: int = 0
    error: str = ""
    truncated: bool = False


def _could_be_sibling(entry: os.DirEntry[str], runner: str, proc_root: Path) -> bool:
    """Decide whether an unreadable entry could be the runner's own child.

    Returns
    -------
    bool
        ``False`` only when both owners are known and differ: under
        ``hidepid`` other users' processes are refused, and the runner's
        children run as its owner. Anything uncertain counts.
    """
    try:
        return entry.stat().st_uid == (proc_root / runner).stat().st_uid
    except OSError:
        return True


def _judge(entry: os.DirEntry[str], runner: str, proc_root: Path) -> str:
    """Judge one process-table entry for the scan.

    Returns
    -------
    str
        ``"worker"`` for a worker of the runner, ``"hidden"`` for an entry
        procfs refused that could be one, and ``""`` for anything else.
    """
    if not entry.name.isdigit():
        return ""
    verdict = _classify(entry.name, runner, proc_root)
    if verdict:
        return "worker"
    if verdict is None and _could_be_sibling(entry, runner, proc_root):
        return "hidden"
    return ""


def _scan_entries(
    entries: cabc.Iterable[os.DirEntry[str]], runner: str, proc_root: Path
) -> _Scan:
    """Judge entries up to ``SCAN_LIMIT``, recording whether the bound cut in.

    Returns
    -------
    _Scan
        The workers found, the hidden entries, and whether entries remained.
    """
    found = []
    hidden = 0
    for count, entry in enumerate(entries):
        if count >= SCAN_LIMIT:
            return _Scan(found, hidden, truncated=True)
        judgement = _judge(entry, runner, proc_root)
        if judgement == "worker":
            found.append(entry.name)
        hidden += judgement == "hidden"
    return _Scan(found, hidden)


def _children(runner: str, proc_root: Path) -> _Scan:
    """List the runner's direct children that look like Lody workers.

    Returns
    -------
    _Scan
        PIDs from at most ``SCAN_LIMIT`` process entries, how many entries
        procfs refused to describe, why the scan failed (if it did), and
        whether the bound cut the scan short.
    """
    try:
        entries = os.scandir(proc_root)
    except OSError as error:
        return _Scan([], error=error.strerror or type(error).__name__)
    with entries:
        return _scan_entries(entries, runner, proc_root)


def resolve_worker(main_pid: str, proc_root: Path = Path("/proc")) -> Worker:
    """Name the process whose memory represents the Lody daemon.

    Parameters
    ----------
    main_pid : str
        The unit's ``MainPID``.
    proc_root : Path
        Directory holding the process tree, injectable for tests.

    Returns
    -------
    Worker
        ``main_pid`` itself for a directly launched ``lody start``; the
        runner's single ``lody start`` child under ``daemon-runner``; or an
        unresolved result whose reason says whether procfs was unreadable, the
        worker is missing (for example between drain and respawn) or it is
        ambiguous.
    """
    cmdline = _read_entry(proc_root / main_pid / "cmdline")
    if cmdline is None:
        return Worker(None, reason=CommandLineUnreadable(main_pid))
    if RUNNER_ARGUMENT not in _argv_of(cmdline)[1:]:
        return Worker(main_pid)
    return _from_scan(main_pid, _children(main_pid, proc_root))


def _from_scan(runner: str, scan: _Scan) -> Worker:
    """Turn a process-table scan into a resolved or explained worker.

    Returns
    -------
    Worker
        The single worker of a complete scan; otherwise an unresolved result
        whose reason names the failure, the gaps, or the lifecycle state.
    """
    reason: Reason
    if scan.error:
        reason = TableUnreadable(scan.error)
    elif len(scan.workers) > 1:
        reason = SeveralWorkers(runner, len(scan.workers))
    elif scan.unreadable or scan.truncated:
        # An entry that could not be read, or one beyond the bound, may be a
        # second worker, so even a single visible worker is not trustworthy.
        limit = SCAN_LIMIT if scan.truncated else None
        reason = LookupIncomplete(runner, scan.unreadable, limit)
    elif scan.workers:
        return Worker(scan.workers[0], runner=runner)
    else:
        reason = NoWorker(runner)
    return Worker(None, runner=runner, reason=reason)


def clock_ticks() -> int:
    """Ask the host how many clock ticks it counts in a second.

    Returns
    -------
    int
        The rate in which procfs counts a process's start.
    """
    return os.sysconf("SC_CLK_TCK")


def start_time(
    pid: str, proc_root: Path = Path("/proc"), ticks: int | None = None
) -> float | None:
    """Date a process from procfs as epoch seconds.

    Parameters
    ----------
    pid : str
        Process whose start time is wanted.
    proc_root : Path
        Directory holding the process tree, injectable for tests.
    ticks : int | None
        Clock ticks in a second, or ``None`` to ask the host.

    Returns
    -------
    float | None
        Boot time plus the process's start ticks, or ``None`` when procfs
        does not provide either.
    """
    _, _, tail = procfs_api.read(proc_root / pid / "stat").rpartition(")")
    fields = tail.split()
    boot = re.search(
        r"^btime (\d+)$", procfs_api.read(proc_root / "stat"), re.MULTILINE
    )
    if len(fields) <= STAT_START_TICKS_INDEX or not boot:
        return None
    if not fields[STAT_START_TICKS_INDEX].isdigit():
        return None
    rate = clock_ticks() if ticks is None else ticks
    return int(boot[1]) + int(fields[STAT_START_TICKS_INDEX]) / rate


def is_replaced(worker: Worker, started: float, proc_root: Path) -> bool:
    """Report whether the runner's worker is no longer the one first resolved.

    Returns
    -------
    bool
        Whether the worker's PID or start time differs from the first reading.
    """
    current = resolve_worker(str(worker.runner), proc_root)
    return (
        current.pid != worker.pid or start_time(str(worker.pid), proc_root) != started
    )
