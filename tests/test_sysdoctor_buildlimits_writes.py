"""Keep failed atomic cache writes from duplicating journal scans."""

import json
import subprocess  # ruff: ignore[suspicious-subprocess-import] - tests exercise the fixed read-only process boundary.
import typing as typ
from pathlib import Path

from test_sysdoctor_buildlimits_cache import (
    METRICS,
    _completed,
    _Probes,
    _report,
)
from test_sysdoctor_buildlimits_cache import (
    clock as clock,
)
from test_sysdoctor_buildlimits_cache import (
    companion as companion,
)
from test_sysdoctor_buildlimits_cache import (
    probes as probes,
)

if typ.TYPE_CHECKING:
    import types

    import pytest


def test_failed_first_marker_never_queries_the_journal(
    companion: types.ModuleType,
    clock: list[float],
    probes: _Probes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Repeated uncached watches must not query when persistence is unavailable."""

    def refuse_replace(_source: Path, _target: Path) -> None:
        """Reject the initial attempt marker before any journal query."""
        message = "injected first marker failure"
        raise PermissionError(message)

    monkeypatch.setattr(Path, "replace", refuse_replace)
    first = companion.collect(3.0)
    clock[0] += 5
    second = companion.collect(3.0)
    assert first["metrics"]["status"] == second["metrics"]["status"] == "unavailable", (
        "Repeated marker failures without old data must remain unavailable"
    )
    assert second["metrics"]["error"] == "cache-write-failed", (
        "The unavailable report must identify persistence failure"
    )
    assert not companion._cache_path().exists(), (
        "Failed marker replacement must not create a cache JSON document"
    )
    assert all(argv[0] != METRICS for argv, _timeout in probes.calls), (
        "An attempt that cannot be persisted must never query the journal"
    )


def test_query_failure_survives_a_failed_result_write(
    companion: types.ModuleType,
    probes: _Probes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A storage fault must not hide the query failure that preceded it."""
    replace = Path.replace
    replacements = []

    def fail_second_replace(source: Path, target: Path) -> Path:
        """Allow the attempt marker but reject the completed result replacement."""
        replacements.append(source)
        if len(replacements) == 2:
            message = "injected result write failure"
            raise PermissionError(message)
        return replace(source, target)

    probes.replies[METRICS] = subprocess.TimeoutExpired(METRICS, 3.0)
    monkeypatch.setattr(Path, "replace", fail_second_replace)
    metrics = companion.collect(3.0)["metrics"]
    assert metrics["status"] == "unavailable", (
        "A timed-out query without earlier data leaves no report to show"
    )
    assert metrics["error"] == "timeout", (
        "The query fault, not the later write fault, must remain the cause"
    )


def test_failed_result_write_retains_marker_and_throttles_the_next_watch(
    companion: types.ModuleType,
    clock: list[float],
    probes: _Probes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Persisted pre-query attempts survive a failed result replacement."""
    companion.collect(3.0)
    path = companion._cache_path()
    original = json.loads(path.read_text())
    clock[0] += 61
    report = _report()
    report["records"] = 1
    probes.replies[METRICS] = _completed(METRICS, report)
    replace = Path.replace
    replacements = []

    def fail_second_replace(source: Path, target: Path) -> Path:
        """Allow the attempt marker but reject the completed report replacement."""
        replacements.append(source)
        if len(replacements) == 2:
            message = "injected result write failure"
            raise PermissionError(message)
        return replace(source, target)

    monkeypatch.setattr(Path, "replace", fail_second_replace)
    fresh = companion.collect(3.0)
    assert fresh["metrics"]["status"] == "fresh", (
        "The current invocation may expose its successful fresh observation"
    )
    assert fresh["metrics"]["error"] == "cache-write-failed", (
        "A failed final replacement must remain visible alongside fresh data"
    )
    assert fresh["metrics"]["report"]["records"] == 1, (
        "Fresh output must retain the new observation rather than the old report"
    )
    marker = json.loads(path.read_text())
    assert marker["error"] == "refresh-unconfirmed", (
        "The persisted marker must identify an unconfirmed refresh"
    )
    assert marker["report"] == original["report"], (
        "A failed result replacement must preserve the old cached report"
    )
    assert marker["collected_at"] == original["collected_at"], (
        "A failed result replacement must preserve the old collection timestamp"
    )
    clock[0] += 5
    stale = companion.collect(3.0)
    assert stale["metrics"]["status"] == "stale", (
        "The following watch must label the retained old report as stale"
    )
    assert stale["metrics"]["error"] == "refresh-unconfirmed", (
        "The following watch must disclose the unconfirmed previous refresh"
    )
    assert stale["metrics"]["report"] == original["report"], (
        "A throttled watch must retain the last durable report"
    )
    assert sum(argv[0] == METRICS for argv, _timeout in probes.calls) == 2, (
        "The failed final write must not permit another query inside sixty seconds"
    )
    clock[0] += 60
    recovered = companion.collect(3.0)
    assert recovered["metrics"]["status"] == "fresh", (
        "A later successful refresh must recover normal freshness"
    )
    assert recovered["metrics"]["report"]["records"] == 1, (
        "Recovery must publish the newly queried observation"
    )
    assert sum(argv[0] == METRICS for argv, _timeout in probes.calls) == 3, (
        "The next journal query is admitted only after the retry interval"
    )
