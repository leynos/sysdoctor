"""Sample kernel-listed Cargo waiters, retaining only observed wait intervals."""

import argparse
import dataclasses
import fcntl
import json
import math
import os
import tempfile
import time
from pathlib import Path

LOCK_NAMES = (".package-cache", ".package-cache-mutate")
MAX_STATE_BYTES = 1024 * 1024
MAX_WAITERS = 4096
MAX_LOCK_BYTES = 16 * 1024 * 1024
MAX_HOLDER_PIDS = 32
MIN_LOCK_FIELDS = 8
MAX_SAMPLE_GAP = 60.0


@dataclasses.dataclass(frozen=True, slots=True)
class _Observation:
    """Group the private observer location and monotonic sampling instant."""

    proc_root: Path
    cache_home: Path
    now: float


def _bounded_text(path: Path, limit: int) -> str:
    """Reject oversized sources rather than silently accepting partial records.

    Returns
    -------
    str
        Complete text within the configured limit.

    Raises
    ------
    ValueError
        If the source exceeds the configured bound.
    """
    with path.open("r", encoding="utf-8") as source:
        value = source.read(limit + 1)
    if len(value) > limit:
        message = "Source exceeds sampler bound"
        raise ValueError(message)
    return value


def _record(line: str) -> tuple[bool, str, int, tuple[int, int, int]] | None:
    """Parse device and inode fields without substring matching.

    Returns
    -------
    tuple or None
        Blocked flag, mode, PID, inode identity; None for malformed rows.
    """
    fields = line.split()
    blocked = len(fields) > 1 and fields[1] == "->"
    if blocked:
        fields.pop(1)
    if len(fields) < MIN_LOCK_FIELDS or fields[3] not in {"READ", "WRITE"}:
        return None
    try:
        major, minor, inode = fields[5].split(":")
        identity = (int(major, 16), int(minor, 16), int(inode))
        return blocked, fields[3], int(fields[4]), identity
    except ValueError:
        return None


def _start_time(proc_root: Path, pid: int) -> str | None:
    """Read Linux process birth ticks, guarding against recycled PIDs.

    Returns
    -------
    str or None
        Birth ticks, or None when process identity is unavailable.
    """
    try:
        stat = _bounded_text(proc_root / str(pid) / "stat", 65536)
        return stat.rsplit(")", 1)[1].split()[19]
    except OSError, ValueError, IndexError:
        return None


def _lock_rows(cargo_home: Path) -> tuple[list[dict], dict]:
    """Identify Cargo files independently of kernel lock visibility.

    Returns
    -------
    tuple[list[dict], dict]
        File assessments and the exact inode-to-assessment lookup.
    """
    locks, identities = [], {}
    for name in LOCK_NAMES:
        row = {
            "name": name,
            "status": "missing",
            "exclusive_holders": 0,
            "shared_holders": 0,
            "holder_pids": [],
            "queue_depth": None,
            "requested_read_waiters": 0,
            "requested_write_waiters": 0,
            "oldest_observed_wait_seconds": None,
            "wait_status": "unknown",
        }
        try:
            stat = (cargo_home / name).stat()
            identities[os.major(stat.st_dev), os.minor(stat.st_dev), stat.st_ino] = row
            row.update(status="ok", queue_depth=0)
        except FileNotFoundError:
            pass
        except OSError:
            row["status"] = "unavailable"
        locks.append(row)
    return locks, identities


def _add_request(row: dict, record: tuple, waiters: dict, proc_root: Path) -> None:
    """Record one granted owner or blocked request without guessing wait duration."""
    blocked, mode, pid, identity = record
    if not blocked:
        field = "exclusive_holders" if mode == "WRITE" else "shared_holders"
        row[field] += 1
        if pid > 0 and len(row["holder_pids"]) < MAX_HOLDER_PIDS:
            row["holder_pids"].append(pid)
        return
    row["queue_depth"] += 1
    if mode in {"READ", "WRITE"}:
        row[f"requested_{mode.lower()}_waiters"] += 1
    start = _start_time(proc_root, pid) if pid > 0 else None
    unknown = start is None or mode not in {"READ", "WRITE"}
    if unknown or len(waiters) >= MAX_WAITERS:
        row["status"] = "partial"
        return
    key = ":".join(map(str, (*identity, pid, start, mode)))
    waiters[key] = row["name"]


def _sample(proc_root: Path, cargo_home: Path) -> tuple[list[dict], dict]:
    """Collect current kernel rows and bounded waiter identities.

    Returns
    -------
    tuple[list[dict], dict]
        Lock assessments and retained waiter identities.
    """
    locks, identities = _lock_rows(cargo_home)
    try:
        source = _bounded_text(proc_root / "locks", MAX_LOCK_BYTES)
    except OSError, ValueError:
        for row in identities.values():
            row.update(status="unavailable", queue_depth=None)
        return locks, {}
    waiters = {}
    malformed = False
    for line in source.splitlines():
        record = _record(line)
        if record is None:
            malformed = True
        elif (row := identities.get(record[3])) is not None:
            _add_request(row, record, waiters, proc_root)
    if malformed:
        for row in identities.values():
            row.update(status="partial", queue_depth=None)
    return locks, waiters


def _load_state(path: Path, boot: str, now: float, max_gap: float) -> tuple[dict, str]:
    """Validate continuity; never trust malformed or stale observation state.

    Returns
    -------
    tuple[dict, str]
        Previous observations and their validity status.
    """
    try:
        state = json.loads(_bounded_text(path, MAX_STATE_BYTES))
        valid = (
            state["version"] == 1
            and state["boot_id"] == boot
            and 0 <= now - state["sampled_at"] <= max_gap
            and isinstance(state["waiters"], dict)
            and len(state["waiters"]) <= MAX_WAITERS
        )
        if valid:
            valid = all(
                isinstance(key, str)
                and isinstance(value, (int, float))
                and math.isfinite(value)
                and 0 <= value <= state["sampled_at"]
                for key, value in state["waiters"].items()
            )
        return (state["waiters"], "ok") if valid else ({}, "reset")
    except FileNotFoundError:
        return {}, "ok"
    except OSError, ValueError, KeyError, TypeError:
        return {}, "reset"


def _write_state(path: Path, state: dict) -> None:
    """Replace a bounded private snapshot atomically.

    Raises
    ------
    ValueError
        If the serialized state exceeds its configured bound.
    """
    payload = json.dumps(state, separators=(",", ":"))
    if len(payload.encode()) > MAX_STATE_BYTES:
        message = "State exceeds sampler bound"
        raise ValueError(message)
    descriptor, temporary = tempfile.mkstemp(prefix=".cargo-cache-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as target:
            target.write(payload)
        Path(temporary).replace(path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _observe(locks: list[dict], waiters: dict, previous: dict, now: float) -> dict:
    """Carry matching sampled identities forward without assuming uninterrupted waits.

    Returns
    -------
    dict
        Current identities mapped to their first observed monotonic instant.
    """
    complete = all(row["status"] in {"ok", "missing"} for row in locks)
    current = {key: previous.get(key, now) for key in waiters} if complete else {}
    for row in locks:
        if row["status"] == "ok":
            ages = [
                now - current[key]
                for key, name in waiters.items()
                if name == row["name"] and key in current
            ]
            row["oldest_observed_wait_seconds"] = max(ages) if ages else None
            row["wait_status"] = (
                "observed"
                if ages
                else ("none" if not row["queue_depth"] else "unknown")
            )
    return current


def _invalidate(directory: Path) -> None:
    """Mark continuity broken without waiting for another observer to release state."""
    try:
        descriptor = os.open(
            directory / "cargo-cache.reset",
            os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW,
            0o600,
        )
        os.close(descriptor)
    except OSError:
        pass


def _take_reset(directory: Path) -> bool:
    """Consume the reset marker atomically.

    Returns
    -------
    bool
        Whether a previous failed observation requested a continuity reset.
    """
    claimed = directory / "cargo-cache.reset-consumed"
    try:
        (directory / "cargo-cache.reset").replace(claimed)
    except FileNotFoundError:
        return False
    claimed.unlink()
    return True


def _stateful(locks: list[dict], waiters: dict, observation: _Observation) -> str:
    """Serialize observers without ever locking Cargo's files.

    Returns
    -------
    str
        Observer state status, separate from current kernel visibility.
    """
    proc_root, now = observation.proc_root, observation.now
    directory = observation.cache_home / "sysdoctor"
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory.chmod(0o700)
        boot = _bounded_text(proc_root / "sys/kernel/random/boot_id", 128).strip()
        if not boot:
            _invalidate(directory)
            return "unavailable"
        descriptor = os.open(
            directory / "cargo-cache.lock",
            os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
            0o600,
        )
        with os.fdopen(descriptor, "w") as lock:
            os.fchmod(lock.fileno(), 0o600)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                _invalidate(directory)
                return "contended"
            state_path = directory / "cargo-cache.json"
            should_reset = _take_reset(directory)
            previous, status = _load_state(state_path, boot, now, MAX_SAMPLE_GAP)
            if should_reset:
                previous, status = {}, "reset"
            current = _observe(locks, waiters, previous, now)
            _write_state(
                state_path,
                {"version": 1, "boot_id": boot, "sampled_at": now, "waiters": current},
            )
            return status
    except OSError, ValueError:
        _invalidate(directory)
        return "unavailable"


def collect(
    proc_root: Path = Path("/proc"),
    cargo_home: Path | None = None,
    cache_home: Path | None = None,
    now: float | None = None,
) -> dict:
    """Collect queues and matching observations of the same waiter.

    Parameters
    ----------
    proc_root : Path
        Linux procfs root, injectable for synthetic fixtures.
    cargo_home : Path, optional
        Cargo cache directory; defaults to CARGO_HOME or ~/.cargo.
    cache_home : Path, optional
        Absolute XDG cache root; defaults to XDG_CACHE_HOME or ~/.cache.
    now : float, optional
        Monotonic observation time; defaults to time.monotonic().
        Gaps exceeding 60 seconds reset prior observations.

    Returns
    -------
    dict
        Versioned JSON-safe snapshot. Durations span matching sampled observations;
        acquisitions between samples may be missed. They are not latency.
        Missing or inaccessible data remains explicit.
    """
    cargo_home = cargo_home or Path(
        os.environ.get("CARGO_HOME", Path.home() / ".cargo")
    )
    cache_home = cache_home or Path(
        os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")
    )
    if not cache_home.is_absolute():
        cache_home = Path.home() / ".cache"
    now = time.monotonic() if now is None else now
    locks, waiters = _sample(proc_root, cargo_home)
    state_status = _stateful(locks, waiters, _Observation(proc_root, cache_home, now))
    if state_status in {"unavailable", "contended"}:
        for row in locks:
            row.update(oldest_observed_wait_seconds=None, wait_status="unknown")
    statuses = {row["status"] for row in locks}
    status = (
        "ok"
        if statuses <= {"ok", "missing"}
        else ("unavailable" if statuses <= {"unavailable", "missing"} else "partial")
    )
    return {
        "version": 1,
        "status": status,
        "state_status": state_status,
        "sampled_at_monotonic": now,
        "duration_kind": "sampled_wait_span",
        "locks": locks,
    }


def main() -> None:
    """Print the read-only kernel snapshot as JSON."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Print JSON (default)")
    parser.parse_args()
    print(json.dumps(collect()))


if __name__ == "__main__":
    main()
