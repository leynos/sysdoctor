"""Own sysdoctor's fixed read-only probes and their argument allowlist.

Every external read the dashboard performs passes through this module. It
validates the complete argument vector against the fixed shapes the dashboard
builds, so a malformed or widened vector returns an unavailable result instead
of starting a process.
"""

import subprocess  # ruff: ignore[suspicious-subprocess-import] - fixed read-only systemd, journal and companion probes behind an exact argument allowlist.
import sys

CODEGRAPH_UNIT = "codegraph-engine.service"
UNITS = (
    "lody-daemon.service",
    CODEGRAPH_UNIT,
    "buildlimits-supervisor.service",
    "buildlimits-sccache.service",
    "buildlimits-compilers.slice",
    "rust-cleanup.service",
    "rust-cleanup.timer",
)
SERVICE_PROPERTIES = (
    "Id,ActiveState,SubState,LoadState,MainPID,ControlGroup,MemoryCurrent,"
    "MemoryHigh,MemoryMax,MemorySwapCurrent,TasksCurrent,TasksMax,"
    "ExecMainStartTimestamp,ExecMainExitTimestamp,ExecMainCode,ExecMainStatus,"
    "Result,UnitFileState,LastTriggerUSec,NextElapseUSecRealtime"
)
LODY_READING_LIMIT = 2000
INDEXING_RECORDS = 30
INDEXING_WINDOW = "-5min"
CLEANUP_RECORDS = 60
COMPANION_MODULES = frozenset({
    "sysdoctor.buildlimits_cli",
    "sysdoctor.cargo_cache",
})
# Interpreter, ``-P``, ``-m``, module name, then ``--json``.
COMPANION_BASE_ARGUMENTS = 5
COMPANION_TIMED_ARGUMENTS = 7
MIN_SYSTEMCTL_ARGUMENTS = 3
MAX_PID_DIGITS = 10
ENGINE_JOURNAL = [
    "sudo",
    "-n",
    "--",
    "/usr/bin/journalctl",
    # Without this flag, an unreadable system journal can silently fall back
    # to the owner's journal and return an empty success.
    "--system",
    "-u",
    CODEGRAPH_UNIT,
    "--since",
    INDEXING_WINDOW,
    "--no-pager",
    "-n",
    str(INDEXING_RECORDS),
    "-o",
    "json",
]
LODY_JOURNAL_MARKER = f"_SYSTEMD_USER_UNIT={UNITS[0]}"
LODY_JOURNAL_TAIL = [
    "--grep",
    r"\[event-loop\]",
    "--no-pager",
    "-n",
    str(LODY_READING_LIMIT),
    "-o",
    "json",
    "--output-fields=MESSAGE",
]
# Records of one OOM read; a full result may have dropped older ones.
LODY_OOM_RECORDS = 2000
# Indexed fields only: "--grep" reads every message the manager wrote, which
# outlasts a probe on a large journal. The ID is systemd's
# SD_MESSAGE_UNIT_OUT_OF_MEMORY. "Reloading finished" has none, so it is found
# by the function that logs it, an internal name: if a systemd release renames
# it, reload lines go missing and repeated notices are read as kills.
LODY_OOM_JOURNAL = [
    "journalctl",
    "--user",
    # Restarts are counted from local midnight; a kill just before it can
    # still explain the first of them.
    "--since",
    "yesterday",
    "MESSAGE_ID=fe6faa94e7774663a0da52717891d8ef",
    "+",
    "_COMM=systemd",
    "CODE_FUNC=invoke_main_loop",
    "--no-pager",
    "-n",
    str(LODY_OOM_RECORDS),
    "-o",
    "json",
    "--output-fields=MESSAGE,USER_UNIT",
]
CLEANUP_JOURNAL = [
    "journalctl",
    "--user",
    "-u",
    "rust-cleanup.service",
    "--no-pager",
    "-n",
    str(CLEANUP_RECORDS),
    "-o",
    "json",
]


def companion_command(module: str, *options: str) -> list[str]:
    """Build the fixed argument vector that runs one bundled companion.

    The companion runs in this interpreter as ``python -P -m <module>``. The
    ``-P`` flag keeps the working directory off the import path, so only the
    installed package can satisfy the module name.

    Parameters
    ----------
    module : str
        Dotted companion module, for example ``sysdoctor.cargo_cache``.
    *options : str
        Arguments following the mandatory ``--json`` flag.

    Returns
    -------
    list[str]
        A vector that :func:`run_probe` accepts for allowlisted companions.

    Examples
    --------
    ``companion_command("sysdoctor.cargo_cache")`` returns
    ``[sys.executable, "-P", "-m", "sysdoctor.cargo_cache", "--json"]``.
    """
    return [sys.executable, "-P", "-m", module, "--json", *options]


def run_probe(argv: list[str], timeout: float) -> tuple[int, str, bool]:
    """Bound a read-only probe without exposing its stderr or arguments.

    Parameters
    ----------
    argv : list[str]
        Complete probe vector, validated before anything is executed.
    timeout : float
        Maximum seconds the probe may run.

    Returns
    -------
    tuple[int, str, bool]
        The exit status, standard output, and whether the probe wrote to
        standard error. The error text itself is discarded. A rejected vector
        reports ``(-1, "", False)`` without starting a process.
    """
    if not _is_allowed(argv):
        return -1, "", False
    try:
        result = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] - argv is an allowlisted list, never a shell.
            argv,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return result.returncode, result.stdout, bool(result.stderr.strip())
    except OSError, UnicodeDecodeError, subprocess.TimeoutExpired:
        return -1, "", False


def command(argv: list[str], timeout: float) -> tuple[int, str]:
    """Bound a read-only probe, discarding any stderr detail.

    Parameters
    ----------
    argv : list[str]
        Complete probe vector, validated before anything is executed.
    timeout : float
        Maximum seconds the probe may run.

    Returns
    -------
    tuple[int, str]
        The exit status and standard output of the allowlisted probe.
    """
    code, output, _complained = run_probe(argv, timeout)
    return code, output


def silent_empty(code: int, output: str, *, complained: bool) -> bool:
    """Report whether journalctl silently matched no records.

    Parameters
    ----------
    code : int
        Probe exit status.
    output : str
        Probe standard output.
    complained : bool
        Whether the probe wrote to standard error.

    Returns
    -------
    bool
        Whether the probe exited 1 with no error and no output.
    """
    if code != 1 or complained:
        return False
    return not output.strip()


def probe_failed(code: int, *, complained: bool, empty: bool) -> bool:
    """Report whether a journal probe failed rather than finding nothing.

    Parameters
    ----------
    code : int
        Probe exit status.
    complained : bool
        Whether the probe wrote to standard error.
    empty : bool
        Whether the probe's empty result is a silent no-match.

    Returns
    -------
    bool
        Whether the probe failed.
    """
    if complained:
        return True
    return code != 0 and not empty


def _is_allowed(argv: list[str]) -> bool:
    """Report whether a vector is one of this module's fixed read-only probes.

    Parameters
    ----------
    argv : list[str]
        Complete probe vector.

    Returns
    -------
    bool
        Whether the vector matches an allowlisted shape exactly.
    """
    if not argv:
        return False
    match argv[0]:
        case "systemctl":
            return _is_systemctl(argv)
        case "journalctl":
            return _is_owner_journal(argv)
        case "sudo":
            return argv == ENGINE_JOURNAL
        case _:
            return _is_companion(argv)


def _is_systemctl(argv: list[str]) -> bool:
    """Report whether a vector is the fixed unit-property read.

    Parameters
    ----------
    argv : list[str]
        Complete probe vector.

    Returns
    -------
    bool
        Whether the vector reads the fixed property set for managed units.
    """
    rest = argv[1:]
    if rest[:1] == ["--user"]:
        rest = rest[1:]
    if len(rest) < MIN_SYSTEMCTL_ARGUMENTS or rest[0] != "show":
        return False
    if rest[-1] != f"--property={SERVICE_PROPERTIES}":
        return False
    return all(unit in UNITS for unit in rest[1:-1])


def _is_owner_journal(argv: list[str]) -> bool:
    """Report whether a vector is one of the fixed owner journal reads.

    Parameters
    ----------
    argv : list[str]
        Complete probe vector.

    Returns
    -------
    bool
        Whether the vector is a Lody journal read or the cleanup read.
    """
    if argv[:2] != ["journalctl", "--user"]:
        return False
    rest = argv[2:]
    if rest[:1] == [LODY_JOURNAL_MARKER]:
        return _is_lody_journal(rest[1:])
    return argv in (CLEANUP_JOURNAL, LODY_OOM_JOURNAL)


def _is_lody_journal(rest: list[str]) -> bool:
    """Report whether a vector reads one live daemon's event-loop records.

    Parameters
    ----------
    rest : list[str]
        The vector after its user-journal prefix.

    Returns
    -------
    bool
        Whether the vector names a live PID and the fixed record query.
    """
    if not rest or not _is_live_pid(rest[0]):
        return False
    return rest[1:] == LODY_JOURNAL_TAIL


def _is_live_pid(argument: str) -> bool:
    """Report whether an argument is a digits-only, non-zero PID selector.

    Parameters
    ----------
    argument : str
        Candidate ``_PID=`` journal selector.

    Returns
    -------
    bool
        Whether the selector names a live process identifier.
    """
    prefix = "_PID="
    if not argument.startswith(prefix):
        return False
    value = argument[len(prefix) :]
    if not value.isascii() or not value.isdecimal():
        return False
    if len(value) > MAX_PID_DIGITS:
        return False
    return int(value) != 0


def _is_companion(argv: list[str]) -> bool:
    """Report whether a vector invokes one bundled companion sampler.

    Parameters
    ----------
    argv : list[str]
        Complete probe vector.

    Returns
    -------
    bool
        Whether the vector runs a fixed companion with a bounded timeout.
    """
    if len(argv) < COMPANION_BASE_ARGUMENTS or argv[0] != sys.executable:
        return False
    if argv[1:3] != ["-P", "-m"] or argv[3] not in COMPANION_MODULES:
        return False
    if argv[4] != "--json":
        return False
    return _is_companion_arguments(argv)


def _is_companion_arguments(argv: list[str]) -> bool:
    """Report whether a companion invocation carries a supported option shape.

    Parameters
    ----------
    argv : list[str]
        Complete probe vector whose executable and module were validated.

    Returns
    -------
    bool
        Whether the vector is a plain JSON read or names a positive timeout.
    """
    if len(argv) == COMPANION_BASE_ARGUMENTS:
        return True
    if len(argv) != COMPANION_TIMED_ARGUMENTS or argv[5] != "--timeout":
        return False
    return _is_timeout(argv[6])


def _is_timeout(argument: str) -> bool:
    """Report whether an argument is a positive timeout in seconds.

    Parameters
    ----------
    argument : str
        Candidate timeout value.

    Returns
    -------
    bool
        Whether the value parses as a positive number.
    """
    try:
        return float(argument) > 0
    except ValueError:
        return False
