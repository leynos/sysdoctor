"""Count live Claude workers for the ``sysdoctor`` dashboard.

The module attributes a project's transcripts to the live Claude process that
owns the working directory, and keeps ambiguous or stale child evidence
explicitly unknown rather than reporting it as running work.
"""

import re
import typing as typ

import sysdoctor.transcripts as transcript_api

if typ.TYPE_CHECKING:
    from pathlib import Path


def _claude_counts(process: Path, home: Path, counts: dict[str, int]) -> None:
    """Inspect one Claude owner's project, preserving stale child uncertainty."""
    try:
        cwd = str((process / "cwd").readlink())
        project = home / ".claude/projects" / re.sub(r"[^a-zA-Z0-9_-]", "-", cwd)
        roots = list(project.glob("*.jsonl"))
        if not roots:
            counts["top_unknown"] += 1
            return
        root = max(roots, key=lambda path: path.stat().st_mtime)
        state, stamp = transcript_api.native_record(root, "claude")
        counts[f"top_{state}"] += 1
        for child in root.with_suffix("").glob("subagents/*.jsonl"):
            child_state, child_stamp = transcript_api.native_record(child, "claude")
            # An unfinished child older than a completed parent may be cancelled
            # or abandoned. Its retained transcript is not proof of running work.
            if (state, child_state) == ("idle", "active") and child_stamp <= stamp:
                child_state = "unknown"
            counts[f"sub_{child_state}"] += 1
    except OSError:
        counts["top_unknown"] += 1


def owned_counts(
    process: Path,
    home: Path,
    counts: dict[str, int],
    workers: dict[str, tuple[Path, str, str]],
) -> None:
    """Avoid attributing the same project transcript to multiple Claude processes."""
    cwd = _agent_cwd(process)
    owners = sum(
        _agent_cwd(candidate) == cwd
        for candidate, kind, _ in workers.values()
        if kind == "claude"
    )
    if cwd is None or owners > 1:
        counts["top_unknown"] += 1
    else:
        _claude_counts(process, home, counts)


def _agent_cwd(process: Path) -> str | None:
    """Resolve working-directory ownership without reading process arguments.

    Returns
    -------
    str | None
        The working directory, or missing ownership evidence.
    """
    try:
        return str((process / "cwd").readlink())
    except OSError:
        return None
