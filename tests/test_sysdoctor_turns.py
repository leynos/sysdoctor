"""Pin the pure turn-state rules and the parent-finished rule."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

import sysdoctor.turns as turns_api


@pytest.mark.parametrize(
    ("parent", "child", "expected"),
    [
        (("finished", 2.0), ("unfinished", 1.0), True),
        (("ended_early", 2.0), ("unfinished", 2.0), True),
        (("finished", 1.0), ("unfinished", 2.0), False),
        (("unfinished", 2.0), ("unfinished", 1.0), False),
        (("finished", 2.0), ("finished", 1.0), False),
        (("finished", None), ("unfinished", None), False),
        (("finished", 2.0), ("unfinished", None), False),
        (("finished", None), ("unfinished", 1.0), False),
        (("finished", 2.0), ("unfinished", 0.0), True),
    ],
    ids=[
        "older-child",
        "equal-stamp",
        "newer-child",
        "unfinished-parent",
        "finished-child",
        "neither-dated",
        "undated-child",
        "undated-parent",
        "epoch-zero-child",
    ],
)
def test_abandoned_by_parent_needs_an_older_unfinished_child(
    parent: tuple[str, float | None],
    child: tuple[str, float | None],
    *,
    expected: bool,
) -> None:
    """Pin the parent-finished rule as a pure function of the two records."""
    assert turns_api.abandoned_by_parent(parent, child) is expected, (
        "only an older unfinished child is abandoned"
    )


@pytest.mark.parametrize(
    ("child", "quiet", "parent", "state"),
    [
        (("unfinished", 1.0), 0.0, ("finished", 2.0), "stale"),
        (("unfinished", 1.0), None, ("ended_early", 2.0), "stale"),
        (("unfinished", 3.0), 0.0, ("finished", 2.0), "working"),
        (("unfinished", 1.0), 0.0, ("unfinished", 2.0), "working"),
        (("finished", 1.0), 0.0, ("finished", 2.0), "finished"),
    ],
    ids=[
        "abandoned-though-just-written",
        "abandoned-without-a-write-time",
        "newer-than-its-parent",
        "parent-still-running",
        "child-ended",
    ],
)
def test_a_child_state_weighs_its_parent_before_recency(
    child: tuple[str, float | None],
    quiet: float | None,
    parent: tuple[str, float | None],
    state: str,
) -> None:
    """The domain returns the state; no caller has to override it."""
    assert turns_api.child_state(child, quiet, parent) == state, (
        "a finished parent outlived only an older unfinished child"
    )


EVIDENCE = st.sampled_from(["unfinished", "finished", "ended_early", "unknown"])
ROLES = st.sampled_from(["top", "sub"])
QUIET = st.none() | st.floats(min_value=0.0, max_value=10**7, allow_nan=False)


@given(evidence=EVIDENCE, quiet=QUIET, role=ROLES)
def test_turn_state_is_total_and_stays_within_the_inventory(
    evidence: str, quiet: float | None, role: str
) -> None:
    """Every input maps to exactly one state the inventory counts."""
    assert turns_api.turn_state(evidence, quiet, role) in turns_api.AGENT_STATES, (
        "every input maps to a state the inventory counts"
    )


@given(evidence=EVIDENCE, quiet=QUIET)
def test_top_level_turns_are_never_stale_or_history(
    evidence: str, quiet: float | None
) -> None:
    """A live process's own turn is never reported as retained history."""
    assert turns_api.turn_state(evidence, quiet, "top") not in {"stale", "history"}, (
        "a live process's own turn is never retained history"
    )


@given(quiet=st.floats(min_value=turns_api.AGENT_HISTORY_SECONDS, max_value=10**9))
def test_a_day_old_child_is_never_working_or_quiet(quiet: float) -> None:
    """Retention overrides recency once a child has been silent for a day."""
    assert turns_api.turn_state("unfinished", quiet, "sub") == "stale", (
        "a day-silent unfinished child is stale"
    )
    for evidence in ("finished", "ended_early"):
        assert turns_api.turn_state(evidence, quiet, "sub") == "history", (
            "a child that ended over a day ago is history"
        )


@given(
    first=st.floats(min_value=0.0, max_value=10**7),
    second=st.floats(min_value=0.0, max_value=10**7),
)
def test_unfinished_children_only_cool_as_they_age(first: float, second: float) -> None:
    """Silence moves a child working, then quiet, then stale, never back."""
    order = ["working", "quiet", "stale"]
    younger, older = sorted((first, second))
    assert order.index(
        turns_api.turn_state("unfinished", younger, "sub")
    ) <= order.index(turns_api.turn_state("unfinished", older, "sub")), (
        "a longer silence never reads as more recent activity"
    )


@pytest.mark.parametrize("evidence", ["finished", "ended_early", "unknown"])
@given(quiet=QUIET)
def test_settled_evidence_survives_recency_for_top_level_turns(
    evidence: str, quiet: float | None
) -> None:
    """Without a day's silence on a child, settled evidence is reported as is."""
    assert turns_api.turn_state(evidence, quiet, "top") == evidence, (
        "recency does not change settled evidence"
    )


@pytest.mark.parametrize(
    ("quiet", "state"),
    [
        (turns_api.AGENT_QUIET_SECONDS - 1, "working"),
        (turns_api.AGENT_QUIET_SECONDS, "quiet"),
        (turns_api.AGENT_HISTORY_SECONDS - 1, "quiet"),
        (turns_api.AGENT_HISTORY_SECONDS, "stale"),
        (None, "unknown"),
    ],
)
def test_child_thresholds_are_exclusive_upper_bounds(
    quiet: float | None, state: str
) -> None:
    """Pin the exact 10-minute and 24-hour boundaries for unfinished children."""
    assert turns_api.turn_state("unfinished", quiet, "sub") == state, (
        "the exact threshold decides the state"
    )


@pytest.mark.parametrize(
    ("evidence", "role"),
    [
        ("unfinished", "top"),
        ("unfinished", "sub"),
        ("finished", "sub"),
        ("ended_early", "sub"),
    ],
)
def test_a_state_that_needs_a_write_time_is_unknown_without_one(
    evidence: str, role: str
) -> None:
    """No write time supports neither a recent state nor a day of silence."""
    assert turns_api.turn_state(evidence, None, role) == "unknown", (
        "unmeasured recency must not be reported as recent or stale"
    )
