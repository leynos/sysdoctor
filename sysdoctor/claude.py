"""Count live Claude workers for the ``sysdoctor`` dashboard.

The module attributes a project's transcripts to the live Claude process that
owns the working directory, and keeps ambiguous or stale child evidence
explicitly unknown rather than reporting it as running work.

It reads transcripts through ``transcripts`` and applies the parent rule from
``turns``. ``agents`` builds a ``Scan`` and calls ``owned_counts`` for each
Claude worker.
"""

import dataclasses
import re
import typing as typ

import sysdoctor.transcripts as transcript_api
import sysdoctor.turns as turn_api

if typ.TYPE_CHECKING:
    from pathlib import Path


@dataclasses.dataclass(frozen=True, slots=True)
class Scan:
    """Where native Claude data lives and the moment recency is measured from."""

    home: Path
    now: float


def _claude_counts(process: Path, scan: Scan, counts: dict[str, int]) -> None:
    """Inspect one Claude owner's project, preserving stale child uncertainty."""
    try:
        cwd = str((process / "cwd").readlink())
        project = scan.home / ".claude/projects" / re.sub(r"[^a-zA-Z0-9_-]", "-", cwd)
        roots = list(project.glob("*.jsonl"))
        if not roots:
            counts["top_unknown"] += 1
            return
        root = max(roots, key=lambda path: path.stat().st_mtime)
        state, parent = transcript_api.observed_turn(root, "claude", "top", scan.now)
        counts[f"top_{state}"] += 1
        # Children run inside the parent process, so a retained transcript is
        # all the evidence there is; recency separates current work from
        # history the session has accumulated since it started.
        for child in root.with_suffix("").glob("subagents/*.jsonl"):
            child_state, record = transcript_api.observed_turn(
                child, "claude", "sub", scan.now
            )
            if turn_api.abandoned_by_parent(parent, record):
                child_state = "stale"
            counts[f"sub_{child_state}"] += 1
    except OSError:
        counts["top_unknown"] += 1


def owned_counts(
    process: Path,
    scan: Scan,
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
        _claude_counts(process, scan, counts)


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
