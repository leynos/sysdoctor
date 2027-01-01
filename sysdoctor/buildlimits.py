"""Format sysdoctor's private buildlimits snapshot without probing the host.

Only the companion command imports this module. Missing observations remain
unknown, and lifetime snapshots are never presented as window deltas.
"""

import dataclasses
import math

import sysdoctor.buildlimits_admission as admission_api


def _mapping(value: object) -> dict[str, object]:
    """Narrow a JSON object without trusting malformed nested sections.

    Returns
    -------
    dict[str, object]
        String-keyed fields, or an empty mapping for a malformed section.
    """
    if not isinstance(value, dict):
        return {}
    return {key: item for key, item in value.items() if isinstance(key, str)}


def _text(value: object) -> str:
    """Keep producer text bounded and free of terminal control characters.

    Returns
    -------
    str
        Sanitized text, or ``n/a`` when no usable string was observed.
    """
    if not isinstance(value, str) or not value.strip():
        return "n/a"
    return " ".join("".join(c if c.isprintable() else " " for c in value).split())[:120]


def _number(value: object) -> str:
    """Render finite non-negative observations without accepting booleans.

    Returns
    -------
    str
        The observed number, or ``n/a`` for unknown or invalid values.
    """
    match value:
        case bool():
            return "n/a"
        case int() if value >= 0:
            return str(value)
        case float() if math.isfinite(value) and value >= 0:
            return f"{value:.3f}".rstrip("0").rstrip(".")
        case _:
            return "n/a"


def _flag(value: object) -> str:
    """Keep an unknown boolean separate from an observed false value.

    Returns
    -------
    str
        ``yes``, ``no``, or ``n/a`` according to the observed flag.
    """
    if isinstance(value, bool):
        return "yes" if value else "no"
    return "n/a"


def _count(value: object, name: str) -> str:
    """Treat absent tokens as zero only inside an observed count mapping.

    Returns
    -------
    str
        Observed count text, or ``n/a`` when the mapping is unavailable.
    """
    return _number(value.get(name, 0)) if isinstance(value, dict) else "n/a"


def _distribution(value: object, names: tuple[str, ...]) -> str:
    """Label each available percentile rather than inventing absent samples.

    Returns
    -------
    str
        Slash-separated requested samples, retaining ``n/a`` for absence.
    """
    samples = _mapping(value)
    return "/".join(_number(samples.get(name)) for name in names)


def _counts(value: object) -> str:
    """Render a bounded mapping of named observation counts.

    Returns
    -------
    str
        Named counts, ``none`` for an observed empty map, or ``n/a``.
    """
    if not isinstance(value, dict):
        return "n/a"
    items = sorted(_mapping(value).items())[:8]
    rendered = ",".join(f"{_text(key)}={_number(number)}" for key, number in items)
    return rendered or "none"


def _admission_fields(data: dict[str, object]) -> dict[str, object]:
    """Present whichever admission facts the document supports as fields.

    Returns
    -------
    dict[str, object]
        The producer's fields, the derived counts, or nothing.
    """
    match admission_api.read_admission(data):
        case admission_api.Reported(value):
            return _mapping(value)
        case admission_api.Derived() as counts:
            return dataclasses.asdict(counts)
        case admission_api.Unavailable():
            return {}


def _admission(live: dict[str, object]) -> str:
    """Keep supervisor health distinct from usable admission readiness.

    Returns
    -------
    str
        Health, readiness and slot counts from the same live observation.
    """
    if live.get("status") != "ok":
        return f"Unavailable: {_text(live.get('error'))}"
    data = _mapping(live.get("data"))
    state = _admission_fields(data)
    healthy = data.get("healthy")
    health = (
        "Healthy"
        if healthy is True
        else "Unhealthy"
        if healthy is False
        else "Health n/a"
    )
    ready = state.get("ready")
    readiness = (
        "ready"
        if ready is True
        else "not ready"
        if ready is False
        else "readiness unavailable"
    )
    return (
        f"{health}; {_text(state.get('state'))} ({readiness}); "
        f"{_text(state.get('reason'))}; {_number(data.get('held'))}/"
        f"{_number(data.get('capacity'))} slots held; "
        f"running {_number(state.get('running'))}, "
        f"draining {_number(state.get('draining'))}, "
        f"server-drain {_number(state.get('server_drain'))}, "
        f"queued {_number(state.get('queued'))}"
    )


def _descriptors(live: dict[str, object]) -> str:
    """Label instantaneous descriptor samples separately from lifetime peaks.

    Returns
    -------
    str
        Current descriptor observations and their labelled lifetime peak.
    """
    data = _mapping(live.get("data"))
    descriptors = _mapping(data.get("descriptors"))
    result = (
        f"open {_number(descriptors.get('open'))}/"
        f"soft {_number(descriptors.get('soft'))}; "
        f"hard {_number(descriptors.get('hard'))}; "
        f"retained {_number(descriptors.get('retained'))}; "
        f"budget {_number(descriptors.get('budget'))}; "
        f"lifetime high-water {_number(descriptors.get('high_water'))}"
    )
    if descriptors.get("sampling_errno") is not None:
        errno = _number(descriptors["sampling_errno"])
        result += f"; descriptor sample unavailable (errno {errno})"
    return result


def _cache(live: dict[str, object]) -> str:
    """Describe cache reachability and automatic recovery without taking action.

    Returns
    -------
    str
        Cache availability, recovery progress, and any operator guidance.
    """
    data = _mapping(live.get("data"))
    recovery = _mapping(data.get("cache_recovery"))
    available = data.get("caching")
    cache = (
        "reachable"
        if available is True
        else "unreachable"
        if available is False
        else "availability n/a"
    )
    result = (
        f"{_text(data.get('cache_mode'))}: {cache}; "
        f"recovery {_text(recovery.get('phase'))}, "
        f"attempts {_number(recovery.get('attempts'))}; "
        f"pending {_flag(recovery.get('pending'))}, "
        f"automatic {_flag(recovery.get('automatic'))}; "
        f"retry in {_number(recovery.get('retry_in'))}s, "
        f"roots waited {_number(recovery.get('roots_waited'))}s"
    )
    if data.get("drain_fault_kind"):
        result += f"; drain fault {_text(data['drain_fault_kind'])}"
    if data.get("recovery_action"):
        kind = (
            "fallback advice"
            if data.get("recovery_action_is_fallback") is True
            else "operator recovery required"
        )
        result += f"; {kind}: {_text(data['recovery_action'])}"
    return result


def _prefix(metrics: dict[str, object]) -> str:
    """Attach freshness and truncation to every historical assessment.

    Returns
    -------
    str
        The query window, observation age, refresh error and truncation warning.
    """
    report = _mapping(metrics.get("report"))
    result = (
        f"15m; {_text(metrics.get('status'))}, "
        f"age {_number(metrics.get('age_seconds'))}s"
    )
    if metrics.get("error"):
        result += f" ({_text(metrics['error'])})"
    if report.get("truncated") is True:
        result += "; TRUNCATED history"
    return result + "; "


def _latency(metrics: dict[str, object]) -> str:
    """Use the supervisor's sampled latency distributions and window maxima.

    Returns
    -------
    str
        Latency samples and a queue maximum, qualified by historical freshness.
    """
    report = _mapping(metrics.get("report"))
    requests = _mapping(report.get("requests"))
    gauges = _mapping(report.get("gauges"))
    wait = _distribution(requests.get("wait_seconds"), ("p50", "p90", "p99", "maximum"))
    runtime = _distribution(requests.get("runtime_seconds"), ("p90", "p99"))
    count = _number(_mapping(requests.get("wait_seconds")).get("count"))
    return (
        _prefix(metrics) + f"wait samples {count}, p50/p90/p99/max {wait}s; "
        f"runtime p90/p99 {runtime}s; "
        f"queue window max {_number(gauges.get('queue_maximum'))}"
    )


def _fallback(value: object) -> str:
    """Express fallback ratio as a percentage without implying cache hits.

    Returns
    -------
    str
        Fallback percentage, or ``n/a`` when no valid ratio was observed.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "n/a"
    return f"{value * 100:.1f}%" if 0 <= value <= 1 else "n/a"


def _outcomes(metrics: dict[str, object]) -> str:
    """Separate compiler outcomes from daemon errors and self-reported adapters.

    Returns
    -------
    str
        Source-separated outcome counts with freshness and query limits.
    """
    report = _mapping(metrics.get("report"))
    requests = _mapping(report.get("requests"))
    outcomes = requests.get("outcomes")
    adapters = _mapping(report.get("adapters"))
    adapter_counts = adapters.get("outcomes")
    transitions = _mapping(report.get("transitions"))
    cache = _mapping(report.get("cache"))
    retries = _mapping(_mapping(report.get("pressure")).get("adapters"))
    return (
        _prefix(metrics) + f"requests completed {_count(outcomes, 'completed')}, "
        f"failed {_count(outcomes, 'failed')}, "
        f"cancelled {_count(outcomes, 'cancelled')}; "
        f"daemon internal errors {_number(transitions.get('internal_errors'))}, "
        f"pool failures {_number(transitions.get('pool_failure_count'))}; "
        f"adapter self-reported completed {_count(adapter_counts, 'completed')}, "
        f"refused {_count(adapter_counts, 'refused')}, "
        f"connect timeout {_count(adapter_counts, 'connect_timeout')}, "
        f"supervisor lost {_count(adapter_counts, 'supervisor_lost')}, "
        f"interrupted {_count(adapter_counts, 'interrupted')}; "
        f"busy retry max {_distribution(retries.get('busy_retries'), ('maximum',))}; "
        f"direct fallbacks {_count(cache.get('paths'), 'direct_fallback')} "
        f"(fallback ratio {_fallback(cache.get('direct_fallback_ratio'))}); "
        f"health/cache transitions {_number(transitions.get('health_transitions'))}/"
        f"{_number(transitions.get('reachability_transitions'))}"
    )


def _drain(value: object) -> str:
    """Label cumulative drain snapshots as observed lifetime maxima.

    Returns
    -------
    str
        Per-operation lifetime maxima, never summed window deltas.
    """
    operations = _mapping(_mapping(value).get("operations"))
    parts = []
    for name, operation in sorted(operations.items())[:4]:
        counters = _mapping(
            _mapping(operation).get("maximum_observed_lifetime_counters")
        )
        values = "/".join(
            _number(counters.get(key)) for key in ("attempts", "failures", "recoveries")
        )
        parts.append(f"{_text(name)} attempts/failures/recoveries " + values)
    return "drain observed lifetime max: " + (", ".join(parts) or "n/a")


def _pressure(metrics: dict[str, object]) -> str:
    """Keep absent pressure observations distinct from zero-valued counters.

    Returns
    -------
    str
        Qualified pressure observations, or an explicit unavailable result.
    """
    report = _mapping(metrics.get("report"))
    if not isinstance(report.get("pressure"), dict):
        return _prefix(metrics) + "Pressure observations unavailable (none reported)"
    pressure = _mapping(report["pressure"])
    accept = _mapping(pressure.get("accept"))
    descriptors = _mapping(pressure.get("descriptors"))
    latest = _mapping(descriptors.get("latest_observed"))
    queue = _mapping(pressure.get("queue"))
    return (
        _prefix(metrics)
        + f"listener paused {_flag(accept.get('latest_observed_paused'))}; "
        "completed pause p90 "
        f"{_distribution(accept.get('completed_pause_seconds'), ('p90',))}s; "
        f"listener errors {_counts(accept.get('errnos'))}; "
        f"latest retained/budget {_number(latest.get('retained'))}/"
        f"{_number(latest.get('budget'))}; "
        "lifetime high-water FD "
        f"{_number(descriptors.get('maximum_observed_lifetime_high_water'))}, "
        f"queue {_number(queue.get('maximum_observed_lifetime_high_water'))}; "
        + _drain(pressure.get("drain"))
    )


def assessments(live: object, metrics: object) -> dict[str, str]:
    """Render the six buildlimits assessments from one structured snapshot.

    Parameters
    ----------
    live : object
        Live status envelope from the companion collector.
    metrics : object
        Cached metrics envelope, including freshness and query errors.

    Returns
    -------
    dict[str, str]
        Bounded, control-free dashboard rows with stable area names.

    Examples
    --------
    Missing observations stay explicit:

    >>> assessments({}, {})["Compile admission"]
    'Unavailable: n/a'
    """
    current, history = _mapping(live), _mapping(metrics)
    rows = {
        "Compile admission": _admission(current),
        "Compiler descriptors": _descriptors(current),
        "Compile cache": _cache(current),
        "Compile latency": _latency(history),
        "Compile outcomes": _outcomes(history),
        "Compile pressure": _pressure(history),
    }
    return {name: value[:2048] for name, value in rows.items()}
