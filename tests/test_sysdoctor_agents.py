"""Exercise agent counts through synthetic procfs and native transcript records."""

import json
import re
import typing as typ

import sysdoctor.agents as agents_api

if typ.TYPE_CHECKING:
    from pathlib import Path


def _process(proc: Path, pid: int, name: str, parent: int = 1) -> Path:
    """Create the procfs fields needed to identify a live native worker."""
    path = proc / str(pid)
    (path / "fd").mkdir(parents=True)
    (path / "comm").write_text(name)
    (path / "stat").write_text(f"{pid} ({name}) S {parent} 0 0")
    return path


def _rollout(path: Path, records: list[dict[str, object]]) -> None:
    """Write complete synthetic JSONL records without any real conversation."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(record) + "\n" for record in records))


def test_codex_agents_share_workers_without_counting_completed_children(
    tmp_path: Path,
) -> None:
    """Count native threads rather than wrappers, retained children or zombies."""
    proc = tmp_path / "proc"
    owner = _process(proc, 20, "codex", 10)
    _process(proc, 10, "codex")  # Supervisor has no transcript of its own.
    _process(proc, 30, "node", 20)
    zombie = _process(proc, 40, "codex")
    (zombie / "stat").write_text("40 (codex) Z 1 0 0")
    for index, (source, event) in enumerate([
        ("cli", "task_started"),
        ({"subagent": {"thread_spawn": {}}}, "task_started"),
        ({"subagent": {"thread_spawn": {}}}, "task_complete"),
    ]):
        path = tmp_path / "sessions" / f"rollout-{index}.jsonl"
        _rollout(
            path,
            [
                {"type": "session_meta", "payload": {"source": source}},
                {"type": "event_msg", "payload": {"type": event}},
            ],
        )
        (owner / "fd" / str(index)).symlink_to(path)
    # The same rollout seen through two descriptors must count only once.
    (owner / "fd" / "9").symlink_to(tmp_path / "sessions/rollout-1.jsonl")
    result = agents_api.agent_inventory(proc, tmp_path)
    assert result["codex"]["top_active"] == 1, "wrappers and zombies are not root turns"
    assert result["codex"]["top_unknown"] == 0, "a supervisor is not an extra agent"
    assert result["codex"]["sub_active"] == 1, "duplicate descriptors count once"
    assert result["codex"]["sub_idle"] == 1, "completed children remain idle"


def test_claude_completed_parent_does_not_make_unfinished_children_running(
    tmp_path: Path,
) -> None:
    """Expose stale child evidence as unknown after the parent has completed."""
    proc = tmp_path / "proc"
    process = _process(proc, 50, "claude")
    cwd = tmp_path / "project"
    cwd.mkdir()
    (process / "cwd").symlink_to(cwd)
    project = tmp_path / ".claude/projects" / re.sub(r"[^a-zA-Z0-9_-]", "-", str(cwd))
    root = project / "root.jsonl"
    _rollout(
        root,
        [
            {
                "type": "assistant",
                "timestamp": "2026-01-01T02:00:00Z",
                "message": {"stop_reason": "end_turn"},
            }
        ],
    )
    _rollout(
        root.with_suffix("") / "subagents/agent-child.jsonl",
        [
            {
                "type": "assistant",
                "timestamp": "2026-01-01T01:00:00Z",
                "message": {"stop_reason": "tool_use"},
            }
        ],
    )
    result = agents_api.agent_inventory(proc, tmp_path)
    assert result["claude"]["top_idle"] == 1, "retained Claude process is idle"
    assert result["claude"]["sub_unknown"] == 1, (
        "stale child state is not proof of running work"
    )
    assert result["claude"]["sub_active"] == 0, (
        "completed parent must not inflate active count"
    )


def test_missing_native_records_are_unknown_instead_of_zero(tmp_path: Path) -> None:
    """Keep a live worker visible when runtime state cannot be read."""
    proc = tmp_path / "proc"
    _process(proc, 60, "codex")
    result = agents_api.agent_inventory(proc, tmp_path)
    assert result["codex"]["top_unknown"] == 1, "missing native state must stay unknown"


def test_claude_counts_active_children_and_retains_missing_state(
    tmp_path: Path,
) -> None:
    """Distinguish working, completed and not-yet-readable native child turns."""
    proc = tmp_path / "proc"
    process = _process(proc, 70, "claude")
    cwd = tmp_path / "project"
    cwd.mkdir()
    (process / "cwd").symlink_to(cwd)
    project = tmp_path / ".claude/projects" / re.sub(r"[^a-zA-Z0-9_-]", "-", str(cwd))
    root = project / "root.jsonl"
    _rollout(root, [{"type": "assistant", "message": {"stop_reason": "tool_use"}}])
    children: dict[str, list[dict[str, object]]] = {
        "working": [{"type": "user", "message": {"content": []}}],
        "done": [{"type": "assistant", "message": {"stop_reason": "end_turn"}}],
        "missing": [],
    }
    for name, records in children.items():
        _rollout(root.with_suffix("") / f"subagents/agent-{name}.jsonl", records)
    result = agents_api.agent_inventory(proc, tmp_path)
    assert result["claude"]["top_active"] == 1, "the parent has unfinished work"
    assert result["claude"]["sub_active"] == 1, "only the unfinished child is active"
    assert result["claude"]["sub_idle"] == 1, "completed child must stay idle"
    assert result["claude"]["sub_unknown"] == 1, "missing child state stays unknown"


def test_unreadable_stop_reason_falls_back_to_an_older_record(tmp_path: Path) -> None:
    """A malformed assistant record cannot abort or decide the state."""
    proc = tmp_path / "proc"
    process = _process(proc, 80, "claude")
    cwd = tmp_path / "project"
    cwd.mkdir()
    (process / "cwd").symlink_to(cwd)
    project = tmp_path / ".claude/projects" / re.sub(r"[^a-zA-Z0-9_-]", "-", str(cwd))
    _rollout(
        project / "root.jsonl",
        [
            {"type": "assistant", "message": {"stop_reason": []}},
            {"type": "assistant", "message": {"stop_reason": "end_turn"}},
        ],
    )

    result = agents_api.agent_inventory(proc, tmp_path)

    assert result["claude"]["top_idle"] == 1, (
        "the older readable record must still supply lifecycle evidence"
    )


def test_undecodable_process_name_cannot_abort_the_inventory(tmp_path: Path) -> None:
    """A damaged comm value is ignored while readable workers are counted."""
    proc = tmp_path / "proc"
    damaged = _process(proc, 90, "codex")
    (damaged / "comm").write_bytes(b"codex\xff")
    (damaged / "stat").write_bytes(b"90 (codex\xff) S 1 0 0")
    healthy = _process(proc, 91, "codex")
    rollout = tmp_path / "sessions/rollout-0.jsonl"
    _rollout(
        rollout,
        [
            {"type": "session_meta", "payload": {"source": "cli"}},
            {"type": "event_msg", "payload": {"type": "task_started"}},
        ],
    )
    (healthy / "fd" / "3").symlink_to(rollout)

    result = agents_api.agent_inventory(proc, tmp_path)

    assert result["codex"]["top_active"] == 1, "the readable worker is still counted"
