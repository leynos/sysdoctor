"""Collect live buildlimits status and a private, bounded journal summary."""

import argparse
import fcntl
import json
import math
import os
import tempfile
import time
import typing as typ
from pathlib import Path

import sysdoctor.buildlimits_probe as probe_api
from sysdoctor.buildlimits import assessments

VERSION = 1
CACHE_TTL = 60.0
MAX_CACHE_BYTES = 1024 * 1024
MAX_TIMEOUT = 30.0
ERROR_TOKENS = frozenset({
    "timeout",
    "command-unavailable",
    "oversized-response",
    "invalid-json",
    "invalid-encoding",
    "metrics-query-failed",
    "invalid-metrics",
    "oversized-summary",
    "cache-write-failed",
    "cache-busy",
    "cache-unavailable",
    "refresh-unconfirmed",
    "unsupported-probe",
})


def _cache_path() -> Path:
    """Resolve a user-private XDG cache, ignoring relative overrides.

    Returns
    -------
    Path
        The metrics summary path in the current user's disposable cache.
    """
    override = Path(os.environ.get("XDG_CACHE_HOME", ""))
    home = override if override.is_absolute() else Path.home() / ".cache"
    return home / "sysdoctor" / "buildlimits-metrics.json"


def _timestamp(value: object, now: float) -> typ.TypeGuard[int | float]:
    """Reject unknown, future or non-finite wall-clock observations.

    Returns
    -------
    bool
        Whether the value is a usable timestamp no later than ``now``.
    """
    if isinstance(value, bool):
        return False
    return isinstance(value, (int, float)) and 0 <= value <= now


def _cache_document(path: Path) -> dict[str, object] | None:
    """Read a complete bounded cache document without following a final symlink.

    Returns
    -------
    dict[str, object] | None
        A decoded cache object, or ``None`` when state is unreadable or invalid.
    """
    try:
        if path.is_symlink():
            return None
        with path.open("rb") as stream:
            contents = stream.read(MAX_CACHE_BYTES + 1)
        decoded = contents.decode("utf-8")
    except OSError, UnicodeError:
        return None
    if len(contents) > MAX_CACHE_BYTES:
        return None
    return probe_api.decode_document(decoded)


def _valid_cached_report(cache: dict[str, object], now: float) -> bool:
    """Require collection identity and ordering before reusing observations.

    Returns
    -------
    bool
        Whether saved observations match this query and their timestamp order.
    """
    report = cache.get("report")
    if report is None:
        return True
    collected, attempted = cache.get("collected_at"), cache.get("attempted_at")
    if not (probe_api.valid_report(report) and _timestamp(collected, now)):
        return False
    return _timestamp(attempted, now) and collected <= attempted


def _compatible_cache(cache: dict[str, object], now: float) -> bool:
    """Decide whether saved metadata describes a usable observation.

    Returns
    -------
    bool
        Whether the version, attempt marker, report shape and error token are
        all acceptable for reuse in this run.
    """
    version = cache.get("version")
    if not probe_api.is_counter(version) or version != VERSION:
        return False
    if not _timestamp(cache.get("attempted_at"), now):
        return False
    if not _valid_cached_report(cache, now):
        return False
    error = cache.get("error")
    return error is None or (isinstance(error, str) and error in ERROR_TOKENS)


def _read_cache(path: Path, now: float) -> dict[str, object]:
    """Reject incompatible cache metadata before considering a previous attempt.

    Returns
    -------
    dict[str, object]
        Validated cache metadata, or an empty mapping for unusable state.
    """
    cache = _cache_document(path)
    if cache is None or not _compatible_cache(cache, now):
        return {}
    return cache


def _recent_attempt(cache: dict[str, object], now: float) -> bool:
    """Throttle failed refreshes as well as successful journal queries.

    Returns
    -------
    bool
        Whether an attempt marker is still inside the sixty-second interval.
    """
    attempted = cache.get("attempted_at")
    return _timestamp(attempted, now) and now - attempted < CACHE_TTL


def _age(collected: object, now: float) -> float | None:
    """Return a non-negative observation age, or ``None`` when unusable.

    Returns
    -------
    float | None
        Seconds since collection, clamped at zero, or ``None`` for a bad stamp.
    """
    return max(0.0, now - collected) if _timestamp(collected, now) else None


def _state(report: object, *, fresh: bool, recent: bool, error: object) -> str:
    """Classify the envelope so a cached report never hides a live failure.

    Returns
    -------
    str
        One of ``unavailable``, ``fresh``, ``cached`` or ``stale``.
    """
    if report is None:
        return "unavailable"
    if fresh:
        return "fresh"
    return "cached" if recent and error is None else "stale"


def _view(
    cache: dict[str, object], now: float, *, fresh: bool = False
) -> dict[str, object]:
    """Expose current cache age and failure state without hiding older data.

    Returns
    -------
    dict[str, object]
        The public metrics envelope, including freshness and an explicit error.
    """
    report = cache.get("report")
    collected = cache.get("collected_at") if report is not None else None
    age = _age(collected, now)
    recent = age is not None and age < CACHE_TTL
    return {
        "status": _state(report, fresh=fresh, recent=recent, error=cache.get("error")),
        "collected_at": collected,
        "age_seconds": round(age, 3) if age is not None else None,
        "error": cache.get("error"),
        "report": report,
    }


def _summary(document: dict[str, object] | None) -> dict[str, object] | None:
    """Drop raw event history so the cached report stays bounded.

    Returns
    -------
    dict[str, object] | None
        The report without its ``history`` key, or ``None`` for no document.
    """
    if document is None:
        return None
    return {key: value for key, value in document.items() if key != "history"}


def _refresh(cache: dict[str, object], timeout: float) -> dict[str, object]:
    """Retain prior observations when a new bounded journal query fails.

    Returns
    -------
    dict[str, object]
        A new attempt record with either fresh or previously collected data.
    """
    code, document, error = probe_api.probe(probe_api.METRICS_COMMAND, timeout)
    report = _summary(document)
    if code:
        error = error or "metrics-query-failed"
    elif not probe_api.valid_report(report):
        error = error or "invalid-metrics"
    elif len(json.dumps(report, allow_nan=False)) > MAX_CACHE_BYTES // 2:
        error = "oversized-summary"
    now = time.time()
    return {
        "version": VERSION,
        "attempted_at": now,
        "collected_at": now if error is None else cache.get("collected_at"),
        "report": report if error is None else cache.get("report"),
        "error": error,
    }


def _write_cache(path: Path, cache: dict[str, object]) -> None:
    """Atomically replace private disposable state without a partial JSON file."""
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as stream:
            temporary = Path(stream.name)
            os.fchmod(stream.fileno(), 0o600)
            json.dump(cache, stream, allow_nan=False)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _locked_metrics(path: Path, timeout: float) -> dict[str, object]:
    """Refresh while holding the stable lock, rechecking another watch's update.

    Returns
    -------
    dict[str, object]
        Metrics qualified by the durable attempt marker and observation age.
    """
    now = time.time()
    cache = _read_cache(path, now)
    if _recent_attempt(cache, now):
        return _view(cache, now)
    marker = {
        "version": VERSION,
        "attempted_at": now,
        "collected_at": cache.get("collected_at"),
        "report": cache.get("report"),
        "error": "refresh-unconfirmed",
    }
    try:
        _write_cache(path, marker)
    except OSError:
        cache["error"] = "cache-write-failed"
        return _view(cache, now)
    refreshed = _refresh(cache, timeout)
    fresh = refreshed.get("error") is None
    try:
        _write_cache(path, refreshed)
    except OSError:
        if fresh:  # A query error is the cause; never hide it behind this one.
            refreshed["error"] = "cache-write-failed"
    return _view(refreshed, time.time(), fresh=fresh)


def _with_lock(
    path: Path, cache: dict[str, object], now: float, timeout: float
) -> dict[str, object]:
    """Refresh under the exclusive lock, naming contention as cache state.

    Returns
    -------
    dict[str, object]
        Metrics from the lock holder, or the prior view when the lock is busy.
    """
    descriptor = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        descriptor = os.open(
            path.with_suffix(".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
        )
        os.fchmod(descriptor, 0o600)
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        cache["error"] = "cache-busy"
        return _view(cache, now)
    except OSError:
        cache["error"] = "cache-unavailable"
        return _view(cache, now)
    else:
        return _locked_metrics(path, timeout)
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _metrics(timeout: float) -> dict[str, object]:
    """Avoid concurrent journal scans and preserve visibility when caching fails.

    Returns
    -------
    dict[str, object]
        Current, stale, or unavailable metrics without waiting for another scan.
    """
    path, now = _cache_path(), time.time()
    cache = _read_cache(path, now)
    if _recent_attempt(cache, now):
        return _view(cache, now)
    return _with_lock(path, cache, now, timeout)


def collect(timeout: float) -> dict[str, object]:
    """Collect live status and a cached historical report for one dashboard.

    Parameters
    ----------
    timeout : float
        Per-command timeout in seconds, greater than zero and at most thirty.

    Returns
    -------
    dict[str, object]
        Version-one snapshot with live data, historical freshness, and six rows.

    Raises
    ------
    ValueError
        If the timeout is non-finite or outside its supported range.

    Examples
    --------
    ``collect(3.0)["metrics"]["status"]`` is ``"cached"`` when a previous
    successful query is less than sixty seconds old.
    """
    invalid = isinstance(timeout, bool) or not math.isfinite(timeout)
    if invalid or not 0 < timeout <= MAX_TIMEOUT:
        message = "timeout must be finite, greater than zero, and at most 30 seconds"
        raise ValueError(message)
    live, metrics = probe_api.live_status(timeout), _metrics(timeout)
    return {
        "version": VERSION,
        "live": live,
        "metrics": metrics,
        "assessments": assessments(live, metrics),
    }


def main() -> int:
    """Render a private snapshot without changing services or compiling code.

    Returns
    -------
    int
        Zero after rendering, or the argument parser's error status.

    Examples
    --------
    Run ``sysdoctor-buildlimits --json --timeout 3`` for the dashboard protocol.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--json", action="store_true", help="Print the versioned snapshot"
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=3.0,
        help="Per-command timeout (0-30s, exclusive of zero)",
    )
    args = parser.parse_args()
    try:
        snapshot = collect(args.timeout)
    except ValueError as error:
        parser.error(str(error))
    if args.json:
        print(json.dumps(snapshot, indent=2, allow_nan=False))
    else:
        rows = typ.cast("dict[str, str]", snapshot["assessments"])
        for name, assessment in rows.items():
            print(f"{name}: {assessment}")
    return 0
