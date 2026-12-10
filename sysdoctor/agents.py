"""Count live native agent turns for the ``sysdoctor`` dashboard.

The module identifies current-user Claude and Codex processes by procfs
ownership, then reads each runtime's own transcripts backwards for lifecycle
evidence. Wrappers, zombies and retained completed children are not active.
"""

import dataclasses
import os
from pathlib import Path

import sysdoctor.claude as claude_api
import sysdoctor.transcripts as transcript_api


def _agent_workers(proc_root: Path) -> dict[str, tuple[Path, str, str]]:
    """Snapshot live current-user native workers, excluding wrappers and zombies.

    Returns
    -------
    dict[str, tuple[Path, str, str]]
        Native process paths, types and parent PIDs keyed by PID.
    """
    workers = {}
    try:
        for process in proc_root.iterdir():
            if not process.name.isdigit():
                continue
            try:
                if process.stat().st_uid != os.getuid():
                    continue
                kind = (process / "comm").read_bytes().decode(errors="replace").strip()
                status = (
                    (process / "stat")
                    .read_bytes()
                    .decode(errors="replace")
                    .rsplit(")", 1)[1]
                    .split()
                )
                if kind in {"claude", "codex"} and status[0] not in {"Z", "X"}:
                    workers[process.name] = (process, kind, status[1])
            except OSError, IndexError:
                continue
    except OSError:
        pass
    return workers


def _worker_rollouts(process: Path) -> set[Path]:
    """Find native rollouts owned by this worker's open file descriptors.

    Returns
    -------
    set[Path]
        Unique runtime transcript paths, never their conversation contents.
    """
    paths = set()
    try:
        for descriptor in (process / "fd").iterdir():
            try:
                path = descriptor.readlink()
            except OSError:
                continue
            if path.name.startswith("rollout-") and path.suffix == ".jsonl":
                paths.add(path)
    except OSError:
        pass
    return paths


def _codex_counts(
    process: Path, counts: dict[str, int], seen: set[Path], *, has_child: bool
) -> None:
    """Count logical threads, excluding the transcript-free app-server supervisor."""
    paths = _worker_rollouts(process)
    if not paths and not has_child:
        counts["top_unknown"] += 1
    for path in paths - seen:
        seen.add(path)
        role = transcript_api.codex_role(path)
        state, _stamp = transcript_api.native_record(path, "codex")
        counts[f"{role}_{state}"] += 1


@dataclasses.dataclass(slots=True)
class _Inventory:
    """State shared while counting one snapshot's native agent workers."""

    home: Path
    workers: dict[str, tuple[Path, str, str]]
    seen: set[Path]
    counts: dict[str, dict[str, int]]


def _count_worker(
    pid: str,
    process: Path,
    kind: str,
    inventory: _Inventory,
) -> None:
    """Count one worker's turns according to its runtime.

    Parameters
    ----------
    pid : str
        Worker process identifier.
    process : Path
        Worker process directory under the injected procfs root.
    kind : str
        Native runtime the worker belongs to.
    inventory : _Inventory
        Shared counting state for this snapshot.
    """
    if kind == "claude":
        claude_api.owned_counts(
            process,
            inventory.home,
            inventory.counts[kind],
            inventory.workers,
        )
        return
    _codex_counts(
        process,
        inventory.counts[kind],
        inventory.seen,
        has_child=_has_child(pid, kind, inventory.workers),
    )


def _has_child(
    pid: str,
    kind: str,
    workers: dict[str, tuple[Path, str, str]],
) -> bool:
    """Report whether a live worker of the same runtime descends from one PID.

    Parameters
    ----------
    pid : str
        Candidate parent process identifier.
    kind : str
        Native runtime both processes must share.
    workers : dict[str, tuple[Path, str, str]]
        Live workers keyed by PID.

    Returns
    -------
    bool
        Whether another worker's parent is this PID.
    """
    return any(
        parent == pid
        for _, child_kind, parent in workers.values()
        if child_kind == kind
    )


def _agent_row(counts: dict[str, int]) -> str:
    """Keep native turn state and missing evidence explicit in the dashboard.

    Returns
    -------
    str
        Human-readable counts of observed agent turn states.
    """
    return "; ".join(
        f"{label}: {counts[role + '_active']} active, {counts[role + '_idle']} idle, "
        f"{counts[role + '_unknown']} unknown"
        for role, label in (("top", "top-level"), ("sub", "sub-agents"))
    )


def agent_rows() -> list[tuple[str, str]]:
    """Render native agent inventory alongside the existing resource rows.

    Returns
    -------
    list[tuple[str, str]]
        One diagnostic row for each supported agent runtime.
    """
    return [
        (f"{kind.title()} agents", _agent_row(counts))
        for kind, counts in agent_inventory().items()
    ]


def agent_inventory(
    proc_root: Path = Path("/proc"), home: Path | None = None
) -> dict[str, dict[str, int]]:
    """Count current-user native agent turns with live process ownership.

    Parameters
    ----------
    proc_root : Path
        Process table, injectable for hermetic tests.
    home : Path | None
        Native runtime data home; defaults to the current user's home.

    Returns
    -------
    dict[str, dict[str, int]]
        Claude and Codex top/sub counts by active, idle or unknown state.
        Active means an unfinished native turn, including tool/API waits.
        Wrappers, zombies and retained completed child turns are not active.
    """
    inventory = _Inventory(
        home or Path.home(),
        _agent_workers(proc_root),
        set(),
        {
            kind: {
                f"{role}_{state}": 0
                for role in ("top", "sub")
                for state in ("active", "idle", "unknown")
            }
            for kind in ("claude", "codex")
        },
    )
    for pid, (process, kind, _parent) in inventory.workers.items():
        _count_worker(pid, process, kind, inventory)
    return inventory.counts
