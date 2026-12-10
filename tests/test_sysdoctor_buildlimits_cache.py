"""Exercise bounded buildlimits probes and private cache lifetime semantics."""

import dataclasses
import json
import os
import stat
import subprocess  # ruff: ignore[suspicious-subprocess-import] - tests exercise the fixed read-only process boundary.
import types
from pathlib import Path

import pytest

import sysdoctor.buildlimits_collect as collect_api

STATUS = "build-limits-status"
METRICS = "build-limits-metrics"


def _report() -> dict:
    """Supply one successful empty window and an intentionally bulky history."""
    return {
        "window_seconds": 900,
        "records": 0,
        "truncated": False,
        "requests": {"outcomes": {}},
        "history": [{"private": "raw record must not survive"}],
    }


def _completed(
    name: str, data: object, code: int = 0
) -> subprocess.CompletedProcess[str]:
    """Keep fixtures at the real subprocess JSON boundary."""
    return subprocess.CompletedProcess([name], code, json.dumps(data), "private stderr")


@dataclasses.dataclass(slots=True)
class _Probes:
    """Retain deterministic responses and the commands a collector requested."""

    replies: dict[str, subprocess.CompletedProcess[str] | Exception]
    calls: list[tuple[tuple[str, ...], object]] = dataclasses.field(
        default_factory=list
    )


@pytest.fixture
def companion(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> types.ModuleType:
    """Isolate the collector's cache from the real host and user cache."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    return collect_api


@pytest.fixture
def clock(companion: types.ModuleType, monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Move the collector's clock without changing pytest's own clock."""
    now = [1000.0]
    monkeypatch.setattr(companion, "time", types.SimpleNamespace(time=lambda: now[0]))
    return now


@pytest.fixture
def probes(companion: types.ModuleType, monkeypatch: pytest.MonkeyPatch) -> _Probes:
    """Record probes and supply safe, realistic command responses."""
    state = _Probes({
        STATUS: _completed(STATUS, {"capacity": 4, "held": 0, "healthy": True}),
        METRICS: _completed(METRICS, _report()),
    })

    def run(
        argv: tuple[str, ...], **options: object
    ) -> subprocess.CompletedProcess[str]:
        """Delegate the subprocess boundary to the recorded probe fixture."""
        state.calls.append((argv, options["timeout"]))
        response = state.replies[argv[0]]
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(
        companion.probe_api,
        "subprocess",
        types.SimpleNamespace(run=run, TimeoutExpired=subprocess.TimeoutExpired),
    )
    return state


def test_live_status_is_fresh_while_history_is_cached(
    companion: types.ModuleType, clock: list[float], probes: _Probes
) -> None:
    """Five-second refreshes must not re-read the journal or cache live status."""
    first = companion.collect(2.0)
    clock[0] += 5
    second = companion.collect(2.0)
    assert first["metrics"]["status"] == "fresh", (
        "An uncached successful summary must be labelled fresh"
    )
    assert second["metrics"]["status"] == "cached", (
        "Reused history must be labelled cached rather than newly observed"
    )
    assert second["metrics"]["age_seconds"] == 5, (
        "Cached history must retain its true five-second age"
    )
    assert [argv[0] for argv, _timeout in probes.calls] == [STATUS, METRICS, STATUS], (
        "Every refresh must probe status while only the first queries the journal"
    )
    assert all(timeout == pytest.approx(2.0) for _argv, timeout in probes.calls), (
        "Every subprocess must receive the requested two-second bound"
    )
    assert probes.calls[1][0] == (
        METRICS,
        "--since",
        "15m",
        "--max-records",
        "10000",
        "--json",
    ), "The journal query must retain its fixed window and record cap"


def test_cache_is_private_and_discards_raw_history(
    companion: types.ModuleType, clock: list[float], probes: _Probes
) -> None:
    """Persist only bounded summary data using owner-only state and locks."""
    snapshot = companion.collect(3.0)
    path = companion._cache_path()
    stored = json.loads(path.read_text())
    assert "history" not in snapshot["metrics"]["report"], (
        "Dashboard JSON must omit raw journal records"
    )
    assert "history" not in stored["report"], (
        "Persisted summaries must omit raw journal records"
    )
    assert "private stderr" not in json.dumps(snapshot), (
        "Private probe stderr must not escape in structured output"
    )
    assert stat.S_IMODE(path.stat().st_mode) == 0o600, (
        "Saved summaries must be readable and writable only by their owner"
    )
    assert stat.S_IMODE(path.with_suffix(".lock").stat().st_mode) == 0o600, (
        "The stable coordination lock must remain owner-only"
    )


def test_truncated_history_metadata_survives_collection_and_cache_reuse(
    companion: types.ModuleType, clock: list[float], probes: _Probes
) -> None:
    """A bounded query must carry its incompleteness warning across refreshes."""
    report = _report()
    report.update(records=10000, truncated=True)
    probes.replies[METRICS] = _completed(METRICS, report)
    first = companion.collect(3.0)
    clock[0] += 5
    second = companion.collect(3.0)
    assert first["metrics"]["report"]["truncated"] is True, (
        "A capped query must retain its truncation flag on first collection"
    )
    assert second["metrics"]["report"]["truncated"] is True, (
        "Cache reuse must not discard the truncation flag"
    )
    assert "TRUNCATED history" in second["assessments"]["Compile latency"], (
        "Cached incomplete history must still warn the dashboard reader"
    )


def test_expired_history_is_refreshed_at_sixty_seconds(
    companion: types.ModuleType, clock: list[float], probes: _Probes
) -> None:
    """The TTL boundary must admit one new query rather than extend old data."""
    companion.collect(3.0)
    clock[0] += 60
    refreshed = companion.collect(3.0)
    assert refreshed["metrics"]["status"] == "fresh", (
        "Reaching the TTL must collect a fresh summary"
    )
    assert refreshed["metrics"]["collected_at"] == 1060, (
        "Collection time must advance only after a successful new query"
    )
    assert sum(argv[0] == METRICS for argv, _timeout in probes.calls) == 2, (
        "Exactly one query must be admitted at the TTL boundary"
    )


def test_failed_refresh_preserves_stale_data_and_throttles_retries(
    companion: types.ModuleType, clock: list[float], probes: _Probes
) -> None:
    """A failed journal query must not erase history or hammer it every refresh."""
    original = companion.collect(3.0)["metrics"]["report"]
    clock[0] += 61
    probes.replies[METRICS] = subprocess.TimeoutExpired([METRICS], 3)
    failed = companion.collect(3.0)
    clock[0] += 5
    retried = companion.collect(3.0)
    assert failed["metrics"]["status"] == retried["metrics"]["status"] == "stale", (
        "Both failed refresh and following watch must label old data stale"
    )
    assert failed["metrics"]["report"] == original, (
        "A query failure must retain the last successful report"
    )
    assert retried["metrics"]["age_seconds"] == 66, (
        "A failed refresh must not reset the old observation age"
    )
    assert retried["metrics"]["error"] == "timeout", (
        "The following watch must retain the bounded timeout reason"
    )
    assert sum(argv[0] == METRICS for argv, _timeout in probes.calls) == 2, (
        "Only the initial and expired query may reach the journal in this interval"
    )


def test_failed_first_query_is_unavailable_and_retry_throttled(
    companion: types.ModuleType, clock: list[float], probes: _Probes
) -> None:
    """No historical sample means unknown values, even after a retryable error."""
    probes.replies[METRICS] = FileNotFoundError("private command path")
    first = companion.collect(3.0)
    clock[0] += 1
    second = companion.collect(3.0)
    assert first["metrics"]["status"] == second["metrics"]["status"] == "unavailable", (
        "A failed first query cannot invent usable historical data"
    )
    assert second["metrics"]["report"] is None, (
        "No report may be synthesized without a successful query"
    )
    assert second["metrics"]["collected_at"] is None, (
        "An unsuccessful first collection must leave its timestamp unknown"
    )
    assert second["live"]["status"] == "ok", (
        "Historical query failure must not hide the independently live status"
    )
    assert sum(argv[0] == METRICS for argv, _timeout in probes.calls) == 1, (
        "The first query failure must throttle the following watch"
    )


def test_busy_cache_returns_old_observations_without_another_query(
    companion: types.ModuleType, clock: list[float], probes: _Probes
) -> None:
    """Concurrent dashboards must not wait for or duplicate a journal scan."""
    companion.collect(3.0)
    clock[0] += 61
    descriptor = os.open(companion._cache_path().with_suffix(".lock"), os.O_RDWR)
    try:
        companion.fcntl.flock(
            descriptor, companion.fcntl.LOCK_EX | companion.fcntl.LOCK_NB
        )
        snapshot = companion.collect(3.0)
    finally:
        os.close(descriptor)
    assert snapshot["metrics"]["status"] == "stale", (
        "An expired snapshot held by another watch must remain explicitly stale"
    )
    assert snapshot["metrics"]["error"] == "cache-busy", (
        "Lock contention must be reported without waiting for the lock"
    )
    assert snapshot["metrics"]["age_seconds"] == 61, (
        "Lock contention must not reset the previous collection age"
    )
    assert sum(argv[0] == METRICS for argv, _timeout in probes.calls) == 1, (
        "A contended cache must not launch a duplicate journal query"
    )


def test_failed_attempt_marker_preserves_old_cache_without_querying(
    companion: types.ModuleType,
    clock: list[float],
    probes: _Probes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No journal query may start when its attempt cannot be persisted first."""
    companion.collect(3.0)
    path = companion._cache_path()
    before = path.read_bytes()
    clock[0] += 61

    def refuse_replace(_source: Path, _target: Path) -> None:
        """Reject replacement without changing the existing cache."""
        message = "injected cache write failure"
        raise PermissionError(message)

    monkeypatch.setattr(Path, "replace", refuse_replace)
    snapshot = companion.collect(3.0)
    clock[0] += 5
    repeated = companion.collect(3.0)
    assert path.read_bytes() == before, (
        "A failed marker replacement must preserve the previous cache bytes"
    )
    assert snapshot["metrics"]["status"] == repeated["metrics"]["status"] == "stale", (
        "Repeated marker failures must keep the old report visibly stale"
    )
    assert snapshot["metrics"]["error"] == "cache-write-failed", (
        "The dashboard must distinguish persistence failure from query failure"
    )
    assert sum(argv[0] == METRICS for argv, _timeout in probes.calls) == 1, (
        "An unpersisted attempt must not launch another journal query"
    )
    assert sorted(p.name for p in path.parent.iterdir()) == [
        "buildlimits-metrics.json",
        "buildlimits-metrics.lock",
    ], "Failed atomic replacement must not leave temporary cache files behind"


@pytest.mark.parametrize("contents", ["{", "null", '{"version":2}', '{"version":true}'])
def test_corrupt_cache_is_replaced_by_a_fresh_query(
    companion: types.ModuleType, clock: list[float], probes: _Probes, contents: str
) -> None:
    """Cache parsing errors must not hide a currently readable journal."""
    path = companion._cache_path()
    path.parent.mkdir()
    path.write_text(contents)
    assert companion.collect(3.0)["metrics"]["status"] == "fresh", (
        "Corrupt disposable state must not prevent a currently readable query"
    )


def test_future_cache_timestamp_is_not_considered_fresh(
    companion: types.ModuleType, clock: list[float], probes: _Probes
) -> None:
    """A wall-clock rollback must not keep future observations fresh forever."""
    companion.collect(3.0)
    clock[0] -= 10
    assert companion.collect(3.0)["metrics"]["status"] == "fresh", (
        "A clock rollback must invalidate future-dated cache freshness"
    )
    assert sum(argv[0] == METRICS for argv, _timeout in probes.calls) == 2, (
        "Future-dated state must not suppress a new query indefinitely"
    )
