"""Exercise the companion protocol across real process and cache boundaries."""

import dataclasses
import json
import os
import stat
import subprocess  # ruff: ignore[suspicious-subprocess-import] - tests exercise the fixed read-only process boundary.
import sys
import typing as typ

if typ.TYPE_CHECKING:
    from pathlib import Path

COMPANION_MODULE = "sysdoctor.buildlimits_cli"
PRODUCER = """#!/usr/bin/env python3
from pathlib import Path
import sys

base = Path(__file__).parent
if Path(__file__).name == "build-limits-status":
    print((base / "status.json").read_text())
else:
    with (base / "metrics-calls").open("a") as stream:
        stream.write("query\\n")
    if (base / "metrics-fail").exists():
        print("fixture failure must remain private", file=sys.stderr)
        raise SystemExit(1)
    print((base / "metrics.json").read_text())
"""


def _invoke(environment: dict[str, str]) -> dict:
    """Run the actual CLI without consulting live buildlimits or user caches."""
    result = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] - argv is a fixed list.
        [sys.executable, "-P", "-m", COMPANION_MODULE, "--json", "--timeout", "1"],
        env=environment,
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert not result.stderr, "Producer errors must not escape the companion"
    return json.loads(result.stdout)


@dataclasses.dataclass(frozen=True, slots=True)
class _Sandbox:
    """Producer stubs, a mutable status document, and an isolated cache."""

    binaries: Path
    status: dict
    status_file: Path
    environment: dict[str, str]
    cache: Path


def _sandbox(tmp_path: Path) -> _Sandbox:
    """Build a healthy producer fixture that never consults live buildlimits."""
    binaries = tmp_path / "bin"
    binaries.mkdir()
    for name in ("build-limits-status", "build-limits-metrics"):
        executable = binaries / name
        executable.write_text(PRODUCER, encoding="utf-8")
        executable.chmod(0o755)
    status = {
        "capacity": 4,
        "held": 0,
        "healthy": True,
        "admission": {"state": "ready", "ready": True, "queued": 0},
    }
    status_file = binaries / "status.json"
    status_file.write_text(json.dumps(status), encoding="utf-8")
    report = {
        "window_seconds": 900,
        "records": 5,
        "truncated": False,
        "requests": {"outcomes": {"completed": 2}},
        "adapters": {"outcomes": {"connect_timeout": 3}},
        "history": [
            {"event": "request_finished"},
            {"event": "request_finished"},
            {"event": "adapter_finished"},
            {"event": "adapter_finished"},
            {"event": "adapter_finished"},
        ],
    }
    (binaries / "metrics.json").write_text(json.dumps(report), encoding="utf-8")
    environment = os.environ.copy()
    environment["PATH"] = str(binaries) + os.pathsep + environment.get("PATH", "")
    environment["XDG_CACHE_HOME"] = str(tmp_path / "cache")
    return _Sandbox(
        binaries=binaries,
        status=status,
        status_file=status_file,
        environment=environment,
        cache=tmp_path / "cache/sysdoctor/buildlimits-metrics.json",
    )


def test_cli_reuses_history_while_reading_live_status(tmp_path: Path) -> None:
    """A second process reuses persisted history but observes changed readiness."""
    sandbox = _sandbox(tmp_path)

    fresh = _invoke(sandbox.environment)
    assert fresh["metrics"]["status"] == "fresh", "Collect the initial journal window"
    assert "history" not in fresh["metrics"]["report"], (
        "Do not persist raw event history"
    )
    assert len(fresh["assessments"]) == 6, "Expose all buildlimits assessment areas"
    assert "connect timeout 3" in fresh["assessments"]["Compile outcomes"], (
        "Preserve an ADR 013 adapter outcome through the actual CLI"
    )

    sandbox.status["held"] = 4
    sandbox.status["admission"] = {"state": "blocked", "ready": False, "queued": 9}
    sandbox.status_file.write_text(json.dumps(sandbox.status), encoding="utf-8")
    cached = _invoke(sandbox.environment)
    assert cached["metrics"]["status"] == "cached", "Reuse history in a fresh process"
    assert "blocked (not ready)" in cached["assessments"]["Compile admission"], (
        "A cached history must not conceal a changed live readiness state"
    )
    assert "queued 9" in cached["assessments"]["Compile admission"], (
        "Read the authoritative queue count without requester metadata"
    )
    calls = sandbox.binaries / "metrics-calls"
    assert calls.read_text(encoding="utf-8").splitlines() == ["query"], (
        "Do not rescan on each refresh"
    )


def test_cli_throttles_failed_refreshes_and_keeps_prior_report(
    tmp_path: Path,
) -> None:
    """A failed refresh stays visible, throttled, private, and non-destructive."""
    sandbox = _sandbox(tmp_path)
    fresh = _invoke(sandbox.environment)

    persisted = json.loads(sandbox.cache.read_text(encoding="utf-8"))
    persisted["attempted_at"] -= 61
    persisted["collected_at"] -= 61
    sandbox.cache.write_text(json.dumps(persisted), encoding="utf-8")
    (sandbox.binaries / "metrics-fail").touch()

    stale = _invoke(sandbox.environment)
    assert stale["metrics"]["status"] == "stale", (
        "Retain old data with explicit staleness"
    )
    assert stale["metrics"]["error"], "Expose the bounded refresh failure reason"
    assert stale["metrics"]["report"] == fresh["metrics"]["report"], (
        "A failed refresh must preserve the prior observed report"
    )

    again = _invoke(sandbox.environment)
    assert again["metrics"]["status"] == "stale", "Keep the failed attempt visible"
    calls = sandbox.binaries / "metrics-calls"
    assert calls.read_text(encoding="utf-8").splitlines() == ["query", "query"], (
        "Throttle failed refreshes across separate CLI processes too"
    )
    assert stat.S_IMODE(sandbox.cache.stat().st_mode) == 0o600, (
        "Persist cache data privately"
    )


def test_an_older_status_document_is_counted_through_the_cli(tmp_path: Path) -> None:
    """A supervisor without ``admission`` still yields counts in the printed row."""
    sandbox = _sandbox(tmp_path)
    legacy = {
        "capacity": 4,
        "held": 2,
        "healthy": True,
        "groups": [{"state": "running"}, {"state": "server-drain"}],
        "queued": [{"request": 7}, {"request": 8}, {"request": 9}],
    }
    sandbox.status_file.write_text(json.dumps(legacy), encoding="utf-8")
    snapshot = _invoke(sandbox.environment)
    row = snapshot["assessments"]["Compile admission"]
    assert "running 1, draining 0, server-drain 1, queued 3" in row, row
    assert "n/a (readiness unavailable)" in row, "no readiness verdict is derived"
    assert "admission" not in snapshot["live"]["data"], "live data stays as received"
