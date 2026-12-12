"""Preserve the meaning of live, sampled, and lifetime buildlimits signals."""

import copy
import typing as typ

import pytest
from hypothesis import given
from hypothesis import strategies as st

import sysdoctor.buildlimits as buildlimits_api

if typ.TYPE_CHECKING:
    from syrupy.assertion import SnapshotAssertion

AREAS = {
    "Compile admission",
    "Compiler descriptors",
    "Compile cache",
    "Compile latency",
    "Compile outcomes",
    "Compile pressure",
}
JSON_VALUES = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats() | st.text(max_size=80),
    lambda children: (
        st.lists(children, max_size=4)
        | st.dictionaries(st.text(max_size=20), children, max_size=4)
    ),
    max_leaves=15,
)
UNKNOWN_NUMBERS = st.one_of(
    st.none(),
    st.booleans(),
    st.text(max_size=40),
    st.sampled_from([float("nan"), float("inf"), float("-inf")]),
    st.integers(max_value=-1),
    st.lists(st.integers(), max_size=3),
)


def _live() -> dict:
    """Describe a healthy supervisor whose admission can still be blocked."""
    return {
        "status": "ok",
        "exit_code": 0,
        "error": None,
        "data": {
            "healthy": True,
            "capacity": 4,
            "held": 4,
            "admission": {
                "state": "blocked",
                "ready": False,
                "reason": "operator recovery needed",
                "running": 0,
                "draining": 0,
                "server_drain": 4,
                "queued": 7,
            },
            "queued": [],
            "descriptors": {
                "open": 13,
                "soft": 524288,
                "hard": 524288,
                "retained": 0,
                "budget": 524252,
                "high_water": 2362,
            },
            "cache_mode": "sccache",
            "caching": False,
            "cache_recovery": {
                "phase": "restarting",
                "attempts": 2,
                "automatic": True,
                "pending": True,
                "retry_in": 0,
                "roots_waited": 5,
            },
        },
    }


def _history() -> dict:
    """Keep window counts and lifetime snapshots deliberately different."""
    return {
        "status": "cached",
        "age_seconds": 10,
        "error": None,
        "report": {
            "window_seconds": 900,
            "records": 30,
            "truncated": False,
            "requests": {
                "outcomes": {"completed": 3, "failed": 2, "cancelled": 1},
                "wait_seconds": {
                    "count": 6,
                    "p50": 0.1,
                    "p90": 0.5,
                    "p99": 1.0,
                    "maximum": 2.0,
                },
                "runtime_seconds": {"p90": 1.2, "p99": 2.3},
            },
            "gauges": {"queue_maximum": 9},
            "adapters": {
                "outcomes": {
                    "completed": 60,
                    "refused": 1,
                    "connect_timeout": 2,
                    "supervisor_lost": 3,
                    "interrupted": 4,
                }
            },
            "transitions": {
                "internal_errors": 0,
                "pool_failure_count": 0,
                "health_transitions": 1,
                "reachability_transitions": 2,
            },
            "cache": {
                "paths": {"cached": 3, "direct_fallback": 1},
                "direct_fallback_ratio": 0.25,
            },
            "pressure": {
                "descriptors": {
                    "latest_observed": {"retained": 1, "budget": 100},
                    "maximum_observed_lifetime_high_water": 200,
                },
                "queue": {"maximum_observed_lifetime_high_water": 394},
                "accept": {
                    "latest_observed_paused": False,
                    "errnos": {"emfile": 1},
                    "completed_pause_seconds": {"p90": 0.3},
                },
                "adapters": {"busy_retries": {"maximum": 3}},
                "drain": {
                    "operations": {
                        "terminate": {
                            "window_observations": 2,
                            "maximum_observed_lifetime_counters": {
                                "attempts": 400,
                                "failures": 2,
                                "recoveries": 1,
                            },
                        }
                    }
                },
            },
        },
    }


def test_healthy_blocked_admission_is_not_displayed_as_ready(
    snapshot: SnapshotAssertion,
) -> None:
    """Healthy accounting does not imply that a retained token can be released."""
    row = buildlimits_api.assessments(_live(), {})["Compile admission"]
    assert row == snapshot, "Snapshot the bounded readiness and slot assessment"
    assert "Healthy; blocked (not ready)" in row, (
        "Healthy accounting must still report blocked admission as not ready"
    )
    assert "queued 7" in row, (
        "Use authoritative queue count, not the empty metadata list"
    )


def test_saturation_remains_usable_admission() -> None:
    """A full pool that is compiling work must not be classified as blocked."""
    live = _live()
    live["data"]["admission"].update(
        state="saturated", ready=True, running=4, server_drain=0
    )
    row = buildlimits_api.assessments(live, {})["Compile admission"]
    assert "saturated (ready)" in row, (
        "A saturated pool that can make progress remains ready"
    )
    assert "running 4" in row, (
        "Running compiler groups must remain visible when all slots are held"
    )


def test_legacy_status_does_not_infer_readiness_from_health() -> None:
    """An older supervisor can be healthy without reporting the readiness contract."""
    live = _live()
    del live["data"]["admission"]
    row = buildlimits_api.assessments(live, {})["Compile admission"]
    assert "Healthy" in row, "Legacy health data must remain visible"
    assert "readiness unavailable" in row, (
        "Missing readiness must not be inferred from supervisor health"
    )


def test_descriptor_counts_and_cache_recovery_remain_separate() -> None:
    """FD retention and cache reachability explain different failure paths."""
    rows = buildlimits_api.assessments(_live(), {})
    assert "open 13/soft 524288" in rows["Compiler descriptors"], (
        "Current open descriptors and their soft limit must remain paired"
    )
    assert "retained 0" in rows["Compiler descriptors"], (
        "An observed zero retained-descriptor count must remain zero"
    )
    assert "lifetime high-water 2362" in rows["Compiler descriptors"], (
        "Descriptor high-water must be explicitly labelled as lifetime data"
    )
    assert "sccache: unreachable" in rows["Compile cache"], (
        "Cache reachability must remain separate from supervisor health"
    )
    assert "recovery restarting, attempts 2" in rows["Compile cache"], (
        "Recovery phase and attempts must be visible together"
    )
    assert "pending yes, automatic yes" in rows["Compile cache"], (
        "Automatic pending recovery must not become operator-required failure"
    )


def test_descriptor_sample_error_does_not_become_a_zero_sample() -> None:
    """A failed FD observation is unknown even when its limit remains known."""
    live = _live()
    live["data"]["descriptors"].update(open=None, sampling_errno=13)
    row = buildlimits_api.assessments(live, {})["Compiler descriptors"]
    assert "open n/a/soft 524288" in row, (
        "An unavailable descriptor sample must not render an observed zero"
    )
    assert "sample unavailable (errno 13)" in row, (
        "A failed descriptor sample must retain its errno classification"
    )


def test_truncation_and_stale_age_accompany_every_historical_row() -> None:
    """Old or capped observations must not look like complete current statistics."""
    history = _history()
    history.update(status="stale", age_seconds=125, error="timeout")
    history["report"]["truncated"] = True
    rows = buildlimits_api.assessments({}, history)
    for name in ("Compile latency", "Compile outcomes", "Compile pressure"):
        assert "stale, age 125s (timeout)" in rows[name], (
            "Every historical row must retain stale age and refresh-error context"
        )
        assert "TRUNCATED history" in rows[name], (
            "Every historical row must disclose the capped query window"
        )


def test_latency_and_outcomes_do_not_confuse_source_failures_with_daemon_faults(
    snapshot: SnapshotAssertion,
) -> None:
    """Failed compilations and bypassed queries are distinct from supervisor errors."""
    rows = buildlimits_api.assessments({}, _history())
    assert {
        name: rows[name] for name in ("Compile latency", "Compile outcomes")
    } == snapshot, "Snapshot the stable window, percentile, and source outcome labels"
    assert "p50/p90/p99/max 0.1/0.5/1/2s" in rows["Compile latency"], (
        "Latency percentiles must retain their names and seconds units"
    )
    assert "queue window max 9" in rows["Compile latency"], (
        "Queue maxima must be labelled as observations from the query window"
    )
    outcomes = rows["Compile outcomes"]
    assert "completed 3, failed 2, cancelled 1" in outcomes, (
        "Compiler outcomes must retain their distinct completion states"
    )
    assert "daemon internal errors 0, pool failures 0" in outcomes, (
        "Failed compilations must not be counted as daemon internal errors"
    )


def test_adapter_outcomes_follow_the_producer_schema() -> None:
    """Report every ADR 013 adapter outcome without inventing producer fields."""
    outcomes = buildlimits_api.assessments({}, _history())["Compile outcomes"]
    assert (
        "adapter self-reported completed 60, refused 1, connect timeout 2, "
        "supervisor lost 3, interrupted 4"
    ) in outcomes, "Report every ADR 013 adapter outcome the producer emits"
    assert "busy retry max 3;" in outcomes, (
        "The producer exposes only busy retries, so no restart figure is invented"
    )


def test_pressure_counter_snapshots_are_labelled_as_lifetime_maxima(
    snapshot: SnapshotAssertion,
) -> None:
    """Cumulative drain counters must not be added or presented as window deltas."""
    row = buildlimits_api.assessments({}, _history())["Compile pressure"]
    assert row == snapshot, (
        "Snapshot lifetime counters separately from pause observations"
    )
    assert "lifetime high-water FD 200, queue 394" in row, (
        "Lifetime descriptor and queue peaks must not be labelled window maxima"
    )
    assert (
        "drain observed lifetime max: terminate attempts/failures/recoveries 400/2/1"
        in row
    ), "Drain snapshots must remain labelled cumulative operation maxima"


def test_empty_window_preserves_unknown_distributions_and_observed_zero_counts() -> (
    None
):
    """An empty readable window has zero outcomes but no latency observations."""
    history = _history()
    history["report"] = {
        "window_seconds": 900,
        "records": 0,
        "truncated": False,
        "requests": {"outcomes": {}, "wait_seconds": {"count": 0, "p50": None}},
        "adapters": {"outcomes": {}},
    }
    rows = buildlimits_api.assessments({}, history)
    assert (
        "wait samples 0, p50/p90/p99/max n/a/n/a/n/a/n/as" in rows["Compile latency"]
    ), "Zero latency samples must leave percentiles unknown"
    assert "requests completed 0, failed 0, cancelled 0" in rows["Compile outcomes"], (
        "An observed empty outcome mapping has zero terminal outcomes"
    )
    assert "Pressure observations unavailable" in rows["Compile pressure"], (
        "Absent pressure observations must not become zero pressure"
    )


@given(live=JSON_VALUES, metrics=JSON_VALUES)
def test_arbitrary_json_shapes_always_produce_six_bounded_control_free_rows(
    live: object, metrics: object
) -> None:
    """Malformed producer fields must not crash or inject terminal controls."""
    before = copy.deepcopy((live, metrics))
    rows = buildlimits_api.assessments(live, metrics)
    assert set(rows) == AREAS, (
        "Malformed producer shapes must retain all six stable assessment names"
    )
    assert all(
        isinstance(value, str) and len(value) <= 2048 for value in rows.values()
    ), "Every assessment must remain a bounded string"
    assert all(
        all(character.isprintable() for character in value) for value in rows.values()
    ), "Producer data must not inject terminal control characters"
    assert repr((live, metrics)) == repr(before), "Rendering must not mutate its input"


@given(value=UNKNOWN_NUMBERS)
def test_unknown_numeric_fields_never_become_observed_zeros(value: object) -> None:
    """Missing, non-finite, boolean and malformed numeric values remain unknown."""
    live = _live()
    live["data"]["descriptors"].update(open=value, retained=value, budget=value)
    row = buildlimits_api.assessments(live, {})["Compiler descriptors"]
    assert "open n/a/soft" in row, (
        "Unknown open-descriptor values must remain unavailable rather than zero"
    )
    assert "retained n/a; budget n/a" in row, (
        "Unknown retention and budget values must remain independently unavailable"
    )


@pytest.mark.parametrize("field", ["reason", "state"])
def test_producer_text_cannot_inject_a_terminal_escape(field: str) -> None:
    """Readiness text is useful, but its raw terminal controls are not."""
    live = _live()
    live["data"]["admission"][field] = "\x1b[31munsafe\nsecond line"
    row = buildlimits_api.assessments(live, {})["Compile admission"]
    assert "\x1b" not in row, "Producer text must not preserve terminal escape bytes"
    assert "\n" not in row, "Producer text must not create extra dashboard lines"
