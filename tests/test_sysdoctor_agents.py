"""Exercise agent counts through synthetic procfs and native transcript records."""

import json
import os
import re
from pathlib import Path

import pytest

import sysdoctor.agents as agents_api
import sysdoctor.turns as turns_api

NOW = 2_000_000_000.0
HOUR = 3600.0


def _process(proc: Path, pid: int, name: str, parent: int = 1) -> Path:
    """Create the procfs fields needed to identify a live native worker."""
    path = proc / str(pid)
    (path / "fd").mkdir(parents=True)
    (path / "comm").write_text(name)
    (path / "stat").write_text(f"{pid} ({name}) S {parent} 0 0")
    return path


def _rollout(path: Path, records: list[dict[str, object]], quiet: float = 0.0) -> None:
    """Write complete synthetic JSONL records, last modified ``quiet`` ago."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(record) + "\n" for record in records))
    os.utime(path, (NOW - quiet, NOW - quiet))


def _claude_root(tmp_path: Path, pid: int = 50) -> Path:
    """Give one live Claude process a project directory and return its root path."""
    process = _process(tmp_path / "proc", pid, "claude")
    cwd = tmp_path / f"project-{pid}"
    cwd.mkdir()
    (process / "cwd").symlink_to(cwd)
    slug = re.sub(r"[^a-zA-Z0-9_-]", "-", str(cwd))
    return tmp_path / ".claude/projects" / slug / "root.jsonl"


def _reply(stop_reason: str | None, stamp: str = "", **extra: object) -> dict:
    """Build an assistant lifecycle record carrying only metadata."""
    return {
        "type": "assistant",
        "timestamp": stamp,
        "message": {"stop_reason": stop_reason},
        **extra,
    }


def _inventory(tmp_path: Path) -> dict[str, dict[str, int]]:
    """Run the inventory against the synthetic process table and home."""
    return agents_api.agent_inventory(tmp_path / "proc", tmp_path, NOW)


def _nonzero(counts: dict[str, int], role: str) -> dict[str, int]:
    """Keep only the populated states for one role, for exact comparisons."""
    prefix = f"{role}_"
    return {
        key.removeprefix(prefix): value
        for key, value in counts.items()
        if key.startswith(prefix) and value
    }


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
        ({"subagent": {"thread_spawn": {}}}, "turn_aborted"),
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
    codex = _inventory(tmp_path)["codex"]
    assert _nonzero(codex, "top") == {"working": 1}, (
        "wrappers, zombies and the supervisor are not extra root turns"
    )
    assert _nonzero(codex, "sub") == {"working": 1, "finished": 1, "ended_early": 1}, (
        "duplicate descriptors count once and an aborted turn is not a finish"
    )


@pytest.mark.parametrize(
    ("event", "state"),
    [("task_started", "stale"), ("task_complete", "history")],
)
def test_a_codex_child_ages_by_its_own_role(
    tmp_path: Path, event: str, state: str
) -> None:
    """A day of silence means something else for a child than for a thread."""
    owner = _process(tmp_path / "proc", 20, "codex")
    path = tmp_path / "sessions" / "rollout-child.jsonl"
    source = {"subagent": {"thread_spawn": {}}}
    _rollout(
        path,
        [
            {"type": "session_meta", "payload": {"source": source}},
            {"type": "event_msg", "payload": {"type": event}},
        ],
        quiet=25 * HOUR,
    )
    (owner / "fd" / "0").symlink_to(path)
    assert _nonzero(_inventory(tmp_path)["codex"], "sub") == {state: 1}, (
        "the rollout's role reaches the turn rules"
    )


def test_claude_completed_parent_makes_unfinished_older_children_stale(
    tmp_path: Path,
) -> None:
    """An unfinished child older than its finished parent is not running work."""
    root = _claude_root(tmp_path)
    _rollout(root, [_reply("end_turn", "2026-01-01T02:00:00Z")], quiet=HOUR)
    _rollout(
        root.with_suffix("") / "subagents/agent-child.jsonl",
        [_reply("tool_use", "2026-01-01T01:00:00Z")],
        quiet=2 * HOUR,
    )
    claude = _inventory(tmp_path)["claude"]
    assert _nonzero(claude, "top") == {"finished": 1}, "the process is idle"
    assert _nonzero(claude, "sub") == {"stale": 1}, (
        "a completed parent must not leave its abandoned child looking active"
    )


def test_missing_native_records_are_unknown_instead_of_zero(tmp_path: Path) -> None:
    """Keep a live worker visible when runtime state cannot be read."""
    _process(tmp_path / "proc", 60, "codex")
    assert _inventory(tmp_path)["codex"]["top_unknown"] == 1, (
        "missing native state must stay unknown"
    )


def test_claude_children_split_by_recency_and_retention(tmp_path: Path) -> None:
    """Separate live child work from quiet, stale and retained transcripts."""
    root = _claude_root(tmp_path, 70)
    _rollout(root, [_reply("tool_use")])
    waiting = {"type": "user", "message": {"content": []}}
    children: dict[str, tuple[list[dict[str, object]], float]] = {
        "working": ([waiting], 60.0),
        "quiet": ([waiting], 2 * HOUR),
        "stale": ([waiting], 25 * HOUR),
        "finished": ([_reply("end_turn")], HOUR),
        "history": ([_reply("end_turn")], 25 * HOUR),
        "unknown": ([], 60.0),
    }
    for state, (records, quiet) in children.items():
        _rollout(
            root.with_suffix("") / f"subagents/agent-{state}.jsonl", records, quiet
        )
    claude = _inventory(tmp_path)["claude"]
    assert _nonzero(claude, "top") == {"working": 1}, "the parent is still writing"
    assert _nonzero(claude, "sub") == dict.fromkeys(children, 1), (
        "each child lands in exactly the state its fixture names"
    )


@pytest.mark.parametrize(
    ("record", "quiet", "state"),
    [
        (_reply("end_turn"), 0.0, "finished"),
        (_reply("stop_sequence"), 0.0, "finished"),
        (_reply("stop_sequence", isApiErrorMessage=True), 0.0, "ended_early"),
        (_reply("max_tokens"), 0.0, "ended_early"),
        (_reply("tool_use"), 60.0, "working"),
        (_reply("tool_use"), 11 * 60.0, "quiet"),
        (_reply(None), 30 * HOUR, "quiet"),
    ],
    ids=[
        "end-turn",
        "stop-sequence",
        "api-error",
        "max-tokens",
        "recent-tool-use",
        "quiet-tool-use",
        "top-level-never-stale",
    ],
)
def test_claude_top_level_state_follows_metadata_and_recency(
    tmp_path: Path, record: dict[str, object], quiet: float, state: str
) -> None:
    """Classify a live process's turn from stop metadata and write recency."""
    _rollout(_claude_root(tmp_path), [record], quiet)
    assert _nonzero(_inventory(tmp_path)["claude"], "top") == {state: 1}, (
        "a failed or truncated reply is not idle, and silence is not work"
    )


def test_agent_row_labels_live_and_historical_states_separately() -> None:
    """Render process states and retained child history under distinct labels."""
    counts: dict[str, int] = {
        f"{role}_{state}": 0
        for role in ("top", "sub")
        for state in turns_api.AGENT_STATES
    }
    counts |= {"top_working": 2, "top_finished": 1, "sub_history": 1106}
    assert agents_api._agent_row(counts) == (
        "top-level: 2 working, 0 quiet >10m, 1 idle, 0 ended early, 0 unknown; "
        "sub-agents: 0 working, 0 quiet >10m, 0 stale, 0 finished <24h, "
        "0 ended early <24h, 0 unknown, 1,106 history >24h"
    ), "finished top-level turns read as idle; old child turns read as history"


def test_unreadable_stop_reason_falls_back_to_an_older_record(tmp_path: Path) -> None:
    """A malformed assistant record cannot abort or decide the state."""
    _rollout(
        _claude_root(tmp_path, 80),
        [
            {"type": "assistant", "message": {"stop_reason": "end_turn"}},
            {"type": "assistant", "message": {"stop_reason": []}},
        ],
    )

    assert _nonzero(_inventory(tmp_path)["claude"], "top") == {"finished": 1}, (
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

    assert _nonzero(_inventory(tmp_path)["codex"], "top") == {"working": 1}, (
        "the readable worker is still counted"
    )


def test_the_latest_lifecycle_record_decides_the_state(tmp_path: Path) -> None:
    """An older finished reply must not mask a turn that has since restarted."""
    _rollout(
        _claude_root(tmp_path),
        [_reply("end_turn", "2026-01-01T00:00:00Z"), _reply("tool_use")],
        quiet=60.0,
    )
    assert _nonzero(_inventory(tmp_path)["claude"], "top") == {"working": 1}, (
        "a restarted turn is current, not the older finished reply"
    )


def test_a_codex_session_header_is_not_lifecycle_evidence(tmp_path: Path) -> None:
    """Metadata after the last event must not hide it."""
    process = _process(tmp_path / "proc", 20, "codex")
    path = tmp_path / "sessions/rollout-0.jsonl"
    _rollout(
        path,
        [
            {"type": "event_msg", "payload": {"type": "task_complete"}},
            {"type": "session_meta", "payload": {"source": "cli"}},
        ],
        quiet=60.0,
    )
    (process / "fd/3").symlink_to(path)
    assert _nonzero(_inventory(tmp_path)["codex"], "top") == {"finished": 1}, (
        "session metadata must not hide the last event"
    )


def test_a_child_newer_than_its_finished_parent_is_still_working(
    tmp_path: Path,
) -> None:
    """Only a child the parent outlived is abandoned; a newer one is current."""
    root = _claude_root(tmp_path)
    _rollout(root, [_reply("end_turn", "2026-01-01T01:00:00Z")], quiet=HOUR)
    _rollout(
        root.with_suffix("") / "subagents/agent-newer.jsonl",
        [_reply("tool_use", "2026-01-01T02:00:00Z")],
        quiet=60.0,
    )
    assert _nonzero(_inventory(tmp_path)["claude"], "sub") == {"working": 1}, (
        "a child newer than its parent is current work"
    )


@pytest.mark.parametrize(
    ("parent", "child", "state"),
    [
        pytest.param(
            "2026-01-01T12:00:00.500Z",
            "2026-01-01T12:00:00Z",
            "stale",
            id="child-without-a-fraction-is-older",
        ),
        pytest.param(
            "2026-01-01T12:00:00Z",
            "2026-01-01T12:00:00.500Z",
            "working",
            id="child-with-a-fraction-is-newer",
        ),
        pytest.param(
            "2026-01-01T12:00:00Z",
            "2026-01-01T13:30:00+02:00",
            "stale",
            id="older-in-another-offset",
        ),
        pytest.param(
            "2026-01-01T12:00:00Z",
            "2026-01-01T11:30:00-02:00",
            "working",
            id="newer-in-another-offset",
        ),
        pytest.param("later", "earlier", "working", id="neither-parses"),
        pytest.param(
            "2026-01-01T12:00:00Z", "2026-01-01", "working", id="child-has-no-zone"
        ),
    ],
)
def test_parent_and_child_are_ordered_by_time_not_text(
    tmp_path: Path, parent: str, child: str, state: str
) -> None:
    """Order instants, and leave a child alone when either stamp cannot be read."""
    root = _claude_root(tmp_path)
    _rollout(root, [_reply("end_turn", parent)], quiet=HOUR)
    _rollout(
        root.with_suffix("") / "subagents/agent-child.jsonl",
        [_reply("tool_use", child)],
        quiet=60.0,
    )
    assert _nonzero(_inventory(tmp_path)["claude"], "sub") == {state: 1}, (
        "the parent outlived only a child whose last record is no later"
    )


def test_a_transcript_that_cannot_be_dated_is_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A write time lost between reading and measuring is not guessed."""
    root = _claude_root(tmp_path)
    _rollout(root, [_reply("tool_use")], quiet=60.0)
    real_stat = Path.stat
    reads: list[Path] = []

    def vanishing(path: Path, **options: bool) -> os.stat_result:
        """Fail once the transcript has been picked and read."""
        if path == root:
            reads.append(path)
            if len(reads) > 1:
                raise FileNotFoundError(path)
        return real_stat(path, **options)

    monkeypatch.setattr(Path, "stat", vanishing)
    assert _nonzero(_inventory(tmp_path)["claude"], "top") == {"unknown": 1}, (
        "unmeasured recency is neither working nor quiet"
    )


def test_the_inventory_leaves_transcripts_unmodified(tmp_path: Path) -> None:
    """Counting is a query: it must not rewrite or touch any transcript."""
    root = _claude_root(tmp_path)
    _rollout(root, [_reply("tool_use")], quiet=60.0)
    before = root.read_bytes(), root.stat().st_mtime_ns
    _inventory(tmp_path)
    assert (root.read_bytes(), root.stat().st_mtime_ns) == before, (
        "counting must not touch a transcript"
    )
