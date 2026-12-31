"""Read the admission counts from both status shapes that hosts emit.

Supervisors installed before buildlimits added the nested ``admission`` object
report only the top-level ``queued`` and ``groups`` lists.
"""

import typing as typ

import pytest

import sysdoctor.buildlimits as buildlimits_api

UNKNOWN_COUNTS = "running n/a, draining n/a, server-drain n/a, queued n/a"


def _legacy(groups: object, queued: object, *, held: int = 4) -> dict[str, typ.Any]:
    """Wrap a status document that has no ``admission`` object."""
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


@pytest.mark.parametrize("queued", [None, 7, ["request"], {"request": 1}])
def test_malformed_queue_stays_unknown(queued: object) -> None:
    """Only a list of request records is countable."""
    row = _row(_legacy(_groups("running"), queued))
    assert "running 1, draining 0, server-drain 0, queued n/a" in row, (
        "An unreadable queue must not hide readable group states"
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
