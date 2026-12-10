"""Hermetic Cargo lock queue and observation-continuity contracts."""

import fcntl
import json
import os
import typing as typ

import pytest

import sysdoctor.cargo_cache as cargo_cache_api

if typ.TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def world(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Provide isolated procfs, Cargo files, and private observer storage.

    Returns
    -------
    tuple[Path, Path, Path]
        Synthetic proc root, Cargo home, and XDG cache root.
    """
    proc, cargo, cache = (tmp_path / name for name in ("proc", "cargo", "cache"))
    (proc / "sys/kernel/random").mkdir(parents=True)
    (proc / "sys/kernel/random/boot_id").write_text("boot-one")
    (proc / "locks").touch()
    cargo.mkdir()
    for name in cargo_cache_api.LOCK_NAMES:
        (cargo / name).touch()
    return proc, cargo, cache


def _line(path: Path, pid: int, *, blocked: bool = False, mode: str = "WRITE") -> str:
    """Create a kernel-format record identifying an actual fixture inode."""
    stat = path.stat()
    identity = f"{os.major(stat.st_dev):02x}:{os.minor(stat.st_dev):02x}:{stat.st_ino}"
    return (
        f"1: {'-> ' if blocked else ''}FLOCK ADVISORY {mode} {pid} {identity} 0 EOF\n"
    )


def _process(proc: Path, pid: int, born: int = 100) -> None:
    """Populate just the stable process birth identity needed by the sampler."""
    directory = proc / str(pid)
    directory.mkdir(exist_ok=True)
    (directory / "stat").write_text(
        f"{pid} (cargo (worker)) S " + "0 " * 18 + str(born)
    )


def _queue(world: tuple[Path, Path, Path], *, mode: str = "WRITE") -> None:
    """Seed one exclusive owner and one kernel-listed waiter."""
    proc, cargo, _ = world
    _process(proc, 200)
    (proc / "locks").write_text(
        _line(cargo / ".package-cache", 100)
        + _line(cargo / ".package-cache", 200, blocked=True, mode=mode)
    )


def _collect(world: tuple[Path, Path, Path], now: float = 10) -> dict:
    """Sample without touching any host process or Cargo files."""
    proc, cargo, cache = world
    return cargo_cache_api.collect(proc, cargo, cache, now)


def test_independent_locks_and_modes(world: tuple[Path, Path, Path]) -> None:
    """Separate granted owners from blocked requests for each cache file."""
    proc, cargo, _ = world
    _queue(world)
    with (proc / "locks").open("a") as output:
        output.write(_line(cargo / ".package-cache-mutate", 300, mode="READ"))
        output.write(_line(cargo / ".package-cache-mutate", 400, mode="READ"))
    snapshot = _collect(world)
    first, second = snapshot["locks"]
    assert snapshot["status"] == "ok", "Complete kernel data must remain usable"
    assert first["exclusive_holders"] == 1, "A blocked write is not a holder"
    assert first["queue_depth"] == 1, "Count only kernel-listed blocked requests"
    assert first["holder_pids"] == [100], "Do not report waiter PID as holder"
    assert second["shared_holders"] == 2, "Shared mutation locks remain independent"
    assert second["queue_depth"] == 0, "A granted shared lock is not a wait"
    assert second["oldest_observed_wait_seconds"] is None, "No wait has no age"


def test_observed_interval_and_departure(world: tuple[Path, Path, Path]) -> None:
    """Retain a sampled span while matching waiter identities remain visible."""
    proc, _, _ = world
    _queue(world)
    assert _collect(world)["locks"][0]["oldest_observed_wait_seconds"] == 0, (
        "First sighting starts at zero"
    )
    assert _collect(world, 25)["locks"][0]["oldest_observed_wait_seconds"] == 15, (
        "Age measures observed interval"
    )
    (proc / "locks").write_text("")
    assert _collect(world, 30)["locks"][0]["oldest_observed_wait_seconds"] is None, (
        "Do not infer acquisition latency"
    )
    _queue(world)
    assert _collect(world, 35)["locks"][0]["oldest_observed_wait_seconds"] == 0, (
        "Reappearing requests start afresh"
    )


@pytest.mark.parametrize(
    "change", ["pid", "inode", "boot", "mode", "regression", "gap"]
)
def test_identity_and_clock_changes_reset_age(
    world: tuple[Path, Path, Path], change: str
) -> None:
    """Reject continuity across identity replacement, reboot, or sampling gaps."""
    proc, cargo, _ = world
    _queue(world)
    _collect(world)
    now = 20
    match change:
        case "pid":
            _process(proc, 200, born=999)
        case "inode":
            (cargo / ".package-cache").rename(cargo / "old-cache")
            (cargo / ".package-cache").touch()
            _queue(world)
        case "boot":
            (proc / "sys/kernel/random/boot_id").write_text("boot-two")
        case "mode":
            _queue(world, mode="READ")
        case "regression":
            now = 9
        case _:
            now = 71
    assert _collect(world, now)["locks"][0]["oldest_observed_wait_seconds"] == 0, (
        "Identity and clock discontinuities reset observed spans"
    )


def test_unidentifiable_waiter_retains_count(world: tuple[Path, Path, Path]) -> None:
    """A vanished or inaccessible waiter makes duration unknown, not queue empty."""
    proc, _, _ = world
    _queue(world)
    _collect(world)
    (proc / "200/stat").unlink()
    snapshot = _collect(world, 20)
    row = snapshot["locks"][0]
    assert snapshot["status"] == "partial", "Lost process identity is incomplete data"
    assert row["queue_depth"] == 1, "The kernel waiter count remains meaningful"
    assert row["oldest_observed_wait_seconds"] is None, "No identity means no age"
    _process(proc, 200)
    assert _collect(world, 30)["locks"][0]["oldest_observed_wait_seconds"] == 0, (
        "Incomplete samples break continuity"
    )


@pytest.mark.parametrize("failure", ["corrupt", "oversized", "write", "contended"])
def test_state_failures_preserve_current_queue(
    world: tuple[Path, Path, Path], failure: str
) -> None:
    """Observer cache problems must never disguise a live kernel waiter."""
    _, _, cache = world
    _queue(world)
    _collect(world)
    state = cache / "sysdoctor/cargo-cache.json"
    lock = None
    match failure:
        case "corrupt":
            state.write_text("not-json")
        case "oversized":
            state.write_text("x" * (cargo_cache_api.MAX_STATE_BYTES + 1))
        case "write":
            state.unlink()
            state.mkdir()
        case _:
            lock = (cache / "sysdoctor/cargo-cache.lock").open("r+")
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        snapshot = _collect(world, 20)
    finally:
        if lock:
            lock.close()
    row = snapshot["locks"][0]
    assert row["queue_depth"] == 1, "State failures cannot erase current queue depth"
    expected = (
        "contended"
        if failure == "contended"
        else "unavailable"
        if failure == "write"
        else "reset"
    )
    assert snapshot["state_status"] == expected, (
        "Expose observer state failure separately"
    )
    expected_age = None if failure in {"write", "contended"} else 0
    assert row["oldest_observed_wait_seconds"] == expected_age, (
        "Never preserve uncertain prior ages"
    )
    if failure == "write":
        state.rmdir()
    if failure in {"write", "contended"}:
        assert _collect(world, 30)["locks"][0]["oldest_observed_wait_seconds"] == 0, (
            "Recovered observer storage must not bridge a failed observation"
        )


def test_missing_and_unavailable_sources(world: tuple[Path, Path, Path]) -> None:
    """Distinguish absent Cargo files from unreadable procfs data."""
    proc, cargo, _ = world
    (cargo / ".package-cache-mutate").unlink()
    (proc / "locks").unlink()
    snapshot = _collect(world)
    assert snapshot["status"] == "unavailable", (
        "Unreadable kernel locks cannot mean no waits"
    )
    assert [row["status"] for row in snapshot["locks"]] == ["unavailable", "missing"], (
        "Report each file's availability independently"
    )
    assert snapshot["locks"][0]["queue_depth"] is None, (
        "Unknown queue depth is not zero"
    )


def test_private_bounded_state(world: tuple[Path, Path, Path]) -> None:
    """Store only current identities in private files, never conversation data."""
    _, _, cache = world
    _queue(world)
    _collect(world)
    directory = cache / "sysdoctor"
    state = directory / "cargo-cache.json"
    assert directory.stat().st_mode & 0o777 == 0o700, (
        "Observer directory must be private"
    )
    assert state.stat().st_mode & 0o777 == 0o600, "Observation state must be private"
    payload = json.loads(state.read_text())
    assert len(payload["waiters"]) == 1, "Persist only the current observed request"
    assert set(payload) == {"version", "boot_id", "sampled_at", "waiters"}, (
        "No process argv or transcript belongs in this cache"
    )


def test_waiter_bound_marks_partial(
    world: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Truncated identity retention must preserve depth and invalidate ages."""
    monkeypatch.setattr(cargo_cache_api, "MAX_WAITERS", 0)
    _queue(world)
    snapshot = _collect(world)
    assert snapshot["locks"][0]["queue_depth"] == 1, (
        "The retention bound must not truncate queue counts"
    )
    assert snapshot["status"] == "partial", "Explicitly report identity truncation"
    assert snapshot["locks"][0]["oldest_observed_wait_seconds"] is None, (
        "Truncation cannot claim wait ages"
    )


@pytest.mark.parametrize("failure", ["malformed", "mode", "oversized"])
def test_incomplete_kernel_input_is_not_an_empty_queue(
    world: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """Reject unknown syntax and over-budget input rather than inventing counts."""
    proc, cargo, _ = world
    if failure == "malformed":
        source = "not a kernel lock record\n"
    else:
        source = _line(cargo / ".package-cache", 100, mode="UNKNOWN")
    if failure == "oversized":
        monkeypatch.setattr(cargo_cache_api, "MAX_LOCK_BYTES", 1)
    (proc / "locks").write_text(source)
    snapshot = _collect(world)
    row = snapshot["locks"][0]
    assert snapshot["status"] != "ok", "Incomplete kernel evidence must be visible"
    assert row["queue_depth"] is None, "Unknown input cannot prove a zero queue"
    assert row["shared_holders"] == 0, "Unknown modes must not become shared locks"


def test_unrelated_inodes_and_pid_display_bound(world: tuple[Path, Path, Path]) -> None:
    """Ignore other files and bound displayed PIDs without truncating holders."""
    proc, cargo, _ = world
    (cargo / "unrelated").touch()
    records = [_line(cargo / "unrelated", 999, blocked=True)]
    records.extend(
        _line(cargo / ".package-cache", pid, mode="READ") for pid in range(100, 140)
    )
    (proc / "locks").write_text("".join(records))
    row = _collect(world)["locks"][0]
    assert row["shared_holders"] == 40, "Display limits must preserve holder counts"
    assert len(row["holder_pids"]) == 32, "Bound local diagnostic output"
    assert row["queue_depth"] == 0, "A different inode is not a Cargo waiter"
