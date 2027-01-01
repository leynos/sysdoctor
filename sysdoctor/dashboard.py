"""Observe Linux health: watch -n 5 sysdoctor; disposable wait state uses XDG cache.

Report the owner's ``lody-daemon.service`` and buildlimits units through the
user systemd manager, and ``codegraph-engine.service`` through the system
manager. One-shot output
can also be watched for Lody WebAssembly memory, recent event-loop readings,
and bounded CodeGraph indexing activity. The Lody memory probe coalesces
writable process-map spans next to guard spans and recognizes the observed
reservation sizes in ``WASM_RESERVATIONS_MIB``. A bounded ``journalctl`` probe
supplies event-loop readings; when no mapped WASM size is found, its
non-ArrayBuffer external-memory value supplies a proxy, with the peak used
for warnings.

The CodeGraph indexing probe runs bounded ``sudo -n -- /usr/bin/journalctl``
against the engine's system unit. It depends on an exact, unit-only sudoers
grant that lets the owner run that one command without a password; provision
the grant with the host's configuration management. Without
that grant, indexing activity is reported unavailable rather than as an
empty journal.
"""

import argparse
import dataclasses
import datetime as dt
import json
import shutil
import textwrap
import time
import typing as typ
from pathlib import Path

import sysdoctor.activity as activity_api
import sysdoctor.buildlimits_snapshot as buildlimits_api
import sysdoctor.cargo_snapshot as cargo_api
import sysdoctor.command as command_api
import sysdoctor.host as host_api
import sysdoctor.lody_instance as instance_api
import sysdoctor.lody_report as report_api
import sysdoctor.lody_restart_scan as scan_api
import sysdoctor.mold as mold_api
import sysdoctor.procfs as procfs_api
import sysdoctor.rows as rows_api

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    import sysdoctor.lody_journal as journal_api

MIN_SAMPLE_SECONDS = 0.05
MAX_SAMPLE_SECONDS = 10.0
MAX_PROBE_TIMEOUT_SECONDS = 30.0
MAX_LOG_WINDOW_MINUTES = 60.0
MIN_TABLE_WIDTH = 40
PROC_ROOT = Path("/proc")


@dataclasses.dataclass(frozen=True, slots=True)
class Edges:
    """What the Lody observation reads from this host, as ``main`` supplies it.

    ``oom_kills`` reads the unit cgroup's counter and ``clock`` gives the time.
    """

    proc_root: Path = PROC_ROOT
    logs: Path = dataclasses.field(default_factory=scan_api.log_directory)
    journal: journal_api.JournalReader = activity_api.journal_output
    clock: cabc.Callable[[], float] = time.time
    oom_kills: cabc.Callable[[dict[str, str]], int | None] = instance_api.oom_kills


def _lody_instance(
    unit: dict[str, str],
    timeout: float,
    window: tuple[float, int | None],
    edges: Edges,
) -> instance_api.Instance:
    """Observe the Lody instance, noting an OOM kill during the sample window.

    Returns
    -------
    instance_api.Instance
        The observation; the cgroup counter counts only when it rose.
    """
    since, before = window
    after = edges.oom_kills(unit)
    rose = before is not None and after is not None and after > before
    now = edges.clock()
    sources = instance_api.Sources(now, edges.proc_root, edges.logs, edges.journal)
    return instance_api.observe(unit, timeout, sources, (since, now) if rose else None)


def dashboard(
    args: argparse.Namespace,
    cargo_cache: dict,
    buildlimits: dict,
    edges: Edges,
) -> tuple[list[tuple[str, str]], instance_api.Instance]:
    """Gather one bounded snapshot, sampling CPU, swap and mold over one window.

    Parameters
    ----------
    args : argparse.Namespace
        Validated command-line options.
    cargo_cache : dict
        Validated Cargo cache lock snapshot.
    buildlimits : dict
        Validated buildlimits snapshot.
    edges : Edges
        What the Lody observation reads from the host.

    Returns
    -------
    tuple[list[tuple[str, str]], sysdoctor.lody_instance.Instance]
        Dashboard rows in display order, each an area and its assessment, and
        the Lody observation they present.
    """
    units = host_api.services(args.timeout)
    lody_unit = units.get(command_api.UNITS[0], {})
    window = (edges.clock(), edges.oom_kills(lody_unit))
    before = host_api.sample()
    mold = mold_api.mold_sample(args.sample)
    after = host_api.sample()
    memory = procfs_api.fields(procfs_api.read(Path("/proc/meminfo")))
    inputs = rows_api.DashboardInputs(
        args,
        units,
        cargo_cache,
        buildlimits,
        mold,
        _lody_instance(lody_unit, args.timeout, window, edges),
    )
    rows = [
        rows_api.memory_row(memory),
        rows_api.swap_row(memory, before, after),
        rows_api.cpu_row(before, after),
        *rows_api.lody_rows(inputs),
        *rows_api.codegraph_rows(inputs),
        *rows_api.compiler_rows(inputs),
        *rows_api.disk_rows(),
        *rows_api.pressure_rows(),
    ]
    return rows, inputs.lody


def _dashboard_parser() -> argparse.ArgumentParser:
    """Build the command-line parser for the diagnostic dashboard.

    Returns
    -------
    argparse.ArgumentParser
        Parser accepting the sampling window, timeouts and output options.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--sample",
        type=float,
        default=3,
        help="CPU, swap and mold linker sample seconds (default: 3)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=3,
        help="Per-command timeout seconds (default: 3)",
    )
    parser.add_argument(
        "--log-window",
        type=float,
        default=5,
        help="Lody log window minutes (default: 5)",
    )
    parser.add_argument(
        "--width", type=int, help="Table width; default is terminal width"
    )
    parser.add_argument(
        "--json", action="store_true", help="Emit JSON instead of a table"
    )
    return parser


def _arguments() -> argparse.Namespace:
    """Parse and validate the command-line options.

    Returns
    -------
    argparse.Namespace
        Validated sampling, timeout, width and output options.
    """
    parser = _dashboard_parser()
    args = parser.parse_args()
    if not _dashboard_ranges(args):
        parser.error(
            "sample must be 0.05\N{EN DASH}10s, timeout 0\N{EN DASH}30s, "
            "log window 0\N{EN DASH}60m (exclusive of zero)"
        )
    if args.width is not None and args.width < MIN_TABLE_WIDTH:
        parser.error(f"width must be at least {MIN_TABLE_WIDTH}")
    return args


def _dashboard_ranges(args: argparse.Namespace) -> bool:
    """Report whether every numeric option is inside its supported range.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed command-line options.

    Returns
    -------
    bool
        Whether the sample window, timeout and log window are acceptable.
    """
    return all((
        MIN_SAMPLE_SECONDS <= args.sample <= MAX_SAMPLE_SECONDS,
        0 < args.timeout <= MAX_PROBE_TIMEOUT_SECONDS,
        0 < args.log_window <= MAX_LOG_WINDOW_MINUTES,
    ))


def _print_table(
    rows: list[tuple[str, str]],
    timestamp: str,
    width: int | None,
) -> None:
    """Print the dashboard as a watch-friendly table.

    Parameters
    ----------
    rows : list[tuple[str, str]]
        Dashboard rows in display order.
    timestamp : str
        Rendered collection time shown in the heading.
    width : int | None
        Requested table width, or ``None`` to use the terminal width.
    """
    width = width or shutil.get_terminal_size((120, 24)).columns
    label_width = max(len(label) for label, _ in rows)
    assessment_width = max(20, width - label_width - 3)
    print(f"sysdoctor | {timestamp} | read-only snapshot")
    print(f"{'Area':<{label_width}}   Assessment")
    print("━" * label_width + "   " + "━" * assessment_width)
    for index, (label, assessment) in enumerate(rows):
        for number, line in enumerate(textwrap.wrap(assessment, assessment_width)):
            print(f"{label if number == 0 else '':<{label_width}}   {line}")
        if index < len(rows) - 1:
            print("─" * label_width + "   " + "─" * assessment_width)


def main(edges: Edges | None = None) -> int:
    """Render a watch-friendly table or machine-readable snapshot.

    Parameters
    ----------
    edges : Edges | None
        What the Lody observation reads from, or ``None`` for this host.

    Returns
    -------
    int
        Zero after either output form was written.
    """
    args = _arguments()
    cargo_cache = cargo_api.cargo_cache_snapshot(args.timeout)
    buildlimits = buildlimits_api.buildlimits_snapshot(args.timeout)
    rows, lody = dashboard(args, cargo_cache, buildlimits, edges or Edges())
    timestamp = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    if args.json:
        print(
            json.dumps(
                {
                    "timestamp": timestamp,
                    "assessments": dict(rows),
                    "cargo_cache": cargo_cache,
                    "buildlimits": buildlimits,
                    "lody": report_api.as_json(lody),
                },
                indent=2,
            )
        )
        return 0
    _print_table(rows, timestamp, args.width)
    return 0
