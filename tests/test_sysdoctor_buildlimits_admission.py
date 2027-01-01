"""Read the admission counts from both status shapes that hosts emit.

Supervisors installed before buildlimits added the nested ``admission`` object
report only the top-level ``queued`` and ``groups`` lists.
"""

import copy
import dataclasses
import typing as typ

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

import sysdoctor.buildlimits as buildlimits_api
import sysdoctor.buildlimits_admission as admission_api

UNKNOWN_COUNTS = "running n/a, draining n/a, server-drain n/a, queued n/a"


def _legacy(
    groups: object, queued: object, *, held: int | None = None
) -> dict[str, typ.Any]:
    """Wrap a status document that has no ``admission`` object.

    The producer holds one token per listed group, so ``held`` follows the list.
    """
    if held is None:
        held = len(groups) if isinstance(groups, list) else 0
    data: dict[str, object] = {"healthy": True, "capacity": 4, "held": held}
    data |= {"groups": groups, "queued": queued}
    return {"status": "ok", "exit_code": 0, "error": None, "data": data}


def _groups(*states: str) -> list[dict[str, object]]:
    """Describe one held group per lifecycle state."""
    return [
        {"group": f"g{index}", "state": state} for index, state in enumerate(states)
    ]


def _requests(count: int) -> list[dict[str, object]]:
    """Describe waiting requests as the status document lists them."""
    return [{"request": index, "waiting_seconds": 0.5} for index in range(count)]


def _section(data: dict[str, object]) -> dict[str, object]:
    """Read the known counts of a document without ``admission``."""
    read = admission_api.read_admission(data)
    assert not isinstance(read, admission_api.Reported), "nothing was reported"
    if isinstance(read, admission_api.Unavailable):
        return {}
    counts = dataclasses.asdict(read)
    return {name: count for name, count in counts.items() if count is not None}


def _row(live: dict[str, typ.Any]) -> str:
    """Render the admission row for one live observation."""
    return buildlimits_api.assessments(live, {})["Compile admission"]


@pytest.mark.parametrize(
    ("groups", "queued", "held", "counts"),
    [
        pytest.param(
            _groups(*["running"] * 4),
            _requests(22),
            4,
            "running 4, draining 0, server-drain 0, queued 22",
            id="saturated-with-queue",
        ),
        pytest.param(
            [],
            [],
            0,
            "running 0, draining 0, server-drain 0, queued 0",
            id="idle",
        ),
        pytest.param(
            _groups("running", "draining", "server-drain", "server-drain"),
            _requests(1),
            4,
            "running 1, draining 1, server-drain 2, queued 1",
            id="draining",
        ),
    ],
)
def test_counts_come_from_the_lists_without_an_admission_object(
    groups: list[dict[str, object]],
    queued: list[dict[str, object]],
    held: int,
    counts: str,
) -> None:
    """The group states and waiting requests of one document are countable."""
    row = _row(_legacy(groups, queued, held=held))
    assert counts in row, "Listed groups and requests must be counted"
    assert "n/a (readiness unavailable); n/a;" in row, (
        "Counts must not turn health or a full pool into a readiness verdict"
    )


@pytest.mark.parametrize(
    "groups",
    [
        pytest.param(None, id="absent"),
        pytest.param({"state": "running"}, id="not-a-list"),
        pytest.param(["running"], id="not-a-mapping"),
        pytest.param([{"group": "g0"}], id="no-state"),
        pytest.param(_groups("running", "paused"), id="unrecognized-state"),
        pytest.param([{"state": ["running"]}], id="unhashable-state"),
    ],
)
def test_malformed_groups_leave_every_group_count_unknown(groups: object) -> None:
    """A partial tally would read as a measurement, so none is shown."""
    row = _row(_legacy(groups, _requests(2)))
    assert "running n/a, draining n/a, server-drain n/a, queued 2" in row, (
        "Unreadable groups must not hide a readable queue or invent zeroes"
    )


@pytest.mark.parametrize(
    "queued",
    [
        None,
        7,
        ["request"],
        {"request": 1},
        [{}],
        [{"request": "1"}],
        [{"request": True}],
        [{"request": 1}, {"waiting_seconds": 0.5}],
    ],
)
def test_malformed_queue_stays_unknown(queued: object) -> None:
    """Only a list of request records is countable."""
    row = _row(_legacy(_groups("running"), queued))
    assert "running 1, draining 0, server-drain 0, queued n/a" in row, (
        "An unreadable queue must not hide readable group states"
    )


@pytest.mark.parametrize(
    ("groups", "held"),
    [
        pytest.param([], 4, id="held-without-groups"),
        pytest.param(_groups("running"), 4, id="fewer-groups-than-held"),
        pytest.param(_groups("running", "draining"), 0, id="more-groups-than-held"),
    ],
)
def test_groups_that_disagree_with_held_leave_group_counts_unknown(
    groups: list[dict[str, object]], held: int
) -> None:
    """One reply lists exactly one group per held token, or it is not coherent."""
    row = _row(_legacy(groups, _requests(1), held=held))
    assert "running n/a, draining n/a, server-drain n/a, queued 1" in row, (
        "A contradiction must not be read as a measurement"
    )


@pytest.mark.parametrize("admission", [None, "ready", {}, {"state": "ready"}])
def test_a_present_admission_object_is_never_backfilled(admission: object) -> None:
    """A producer that reports ``admission`` owns the counts, even badly."""
    live = _legacy(_groups("running"), _requests(3))
    live["data"]["admission"] = admission
    assert UNKNOWN_COUNTS in _row(live), (
        "Lists must not stand in for counts that the producer should report"
    )


def test_unavailable_status_reports_no_counts() -> None:
    """A failed probe has nothing to count."""
    live: dict[str, typ.Any] = {"status": "unavailable", "data": None}
    live["error"] = "timeout"
    assert _row(live) == "Unavailable: timeout", "A failed probe must stay failed"


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        pytest.param(
            {"admission": None, "groups": [], "queued": []},
            admission_api.Reported(None),
            id="producer-even-when-unusable",
        ),
        pytest.param(
            {"held": 0, "groups": [], "queued": None},
            admission_api.Derived(running=0, draining=0, server_drain=0),
            id="derived-in-part",
        ),
        pytest.param(
            {"held": 1, "groups": [], "queued": None},
            admission_api.Unavailable(),
            id="nothing-available",
        ),
    ],
)
def test_the_result_says_where_the_counts_came_from(
    data: dict[str, object], expected: admission_api.Admission
) -> None:
    """A caller can tell the producer's object, derived counts and none apart."""
    assert admission_api.read_admission(data) == expected, "one source per result"


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(
            _legacy(_groups("running", "draining"), _requests(2))["data"], id="lists"
        ),
        pytest.param({"admission": {"queued": 1}, "queued": [{}]}, id="producer"),
    ],
)
def test_reading_does_not_modify_the_document(data: dict[str, object]) -> None:
    """The live data is also published in ``--json``, so it stays as received."""
    received = copy.deepcopy(data)
    admission_api.read_admission(data)
    assert data == received, "the document must not change"


_STATES = st.lists(st.sampled_from(sorted(admission_api.GROUP_COUNTERS)), max_size=8)
_BAD_GROUPS = st.sampled_from([None, "running", {}, {"state": 1}, {"state": "paused"}])
_BAD_REQUESTS = st.sampled_from([None, 3, {}, {"request": "1"}, {"request": -1}])


# No deadline: these check counting, and a loaded runner can stall any example.
@settings(deadline=None)
@given(states=_STATES, waiting=st.integers(min_value=0, max_value=8))
def test_group_counts_sum_to_the_listed_groups(states: list[str], waiting: int) -> None:
    """Every listed group and request is counted exactly once."""
    data = _legacy(_groups(*states), _requests(waiting))["data"]
    section = _section(data)
    queued = section.pop("queued")
    assert sum(typ.cast("dict[str, int]", section).values()) == len(states), (
        "one count per held group"
    )
    assert queued == waiting, "one count per waiting request"


@settings(deadline=None)
@given(states=_STATES, bad=_BAD_GROUPS, position=st.integers(0, 8))
def test_any_bad_group_makes_the_group_counts_unknown(
    states: list[str], bad: object, position: int
) -> None:
    """One entry that cannot be read spoils the tally, wherever it is."""
    groups: list[object] = [*_groups(*states)]
    groups.insert(position, bad)
    section = _section(_legacy(groups, [])["data"])
    assert section == {"queued": 0}, "no partial tally"


@settings(deadline=None)
@given(
    waiting=st.integers(min_value=0, max_value=8),
    bad=_BAD_REQUESTS,
    position=st.integers(0, 8),
)
def test_any_bad_request_makes_the_queue_count_unknown(
    waiting: int, bad: object, position: int
) -> None:
    """One record without a request identifier leaves the queue unknown."""
    queued: list[object] = [*_requests(waiting)]
    queued.insert(position, bad)
    section = _section(_legacy([], queued)["data"])
    assert "queued" not in section, "no partial queue length"
