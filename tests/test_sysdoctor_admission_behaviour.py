"""Run the compile admission scenarios through the companion command line."""

import json
from pathlib import Path  # ruff: ignore[typing-only-standard-library-import] - pytest-bdd resolves step annotations at run time.

from pytest_bdd import given, parsers, scenarios, then, when
from test_sysdoctor_buildlimits_cli import _invoke, _sandbox

scenarios("features/compile_admission.feature")


@given(
    parsers.parse("an older supervisor holding {held:d} of {capacity:d} slots"),
    target_fixture="document",
)
def older_supervisor(held: int, capacity: int) -> dict[str, object]:
    """Start a status document that has no ``admission`` object."""
    return {"capacity": capacity, "held": held, "healthy": True}


@given(parsers.parse('it lists the groups "{states}"'))
def listed_groups(document: dict[str, object], states: str) -> None:
    """List one held group per named state."""
    document["groups"] = [{"state": state} for state in states.split(", ")]


@given("it lists no groups")
def no_groups(document: dict[str, object]) -> None:
    """Leave the group list empty."""
    document["groups"] = []


@given(parsers.parse("it lists {count:d} waiting requests"))
def waiting_requests(document: dict[str, object], count: int) -> None:
    """List the queued requests by identifier."""
    document["queued"] = [{"request": number} for number in range(1, count + 1)]


@when("the companion reports compile admission", target_fixture="snapshot")
def report(document: dict[str, object], tmp_path: Path) -> dict:
    """Serve the document from a stub producer and run the real command."""
    sandbox = _sandbox(tmp_path)
    sandbox.status_file.write_text(json.dumps(document), encoding="utf-8")
    return _invoke(sandbox.environment)


@then(parsers.parse('the row shows "{counts}"'))
def row_shows(snapshot: dict, counts: str) -> None:
    """Check the counts in the printed assessment."""
    row = snapshot["assessments"]["Compile admission"]
    assert counts in row, row


@then("the row gives no readiness verdict")
def no_verdict(snapshot: dict) -> None:
    """Check that readiness stays unavailable without the producer's judgement."""
    row = snapshot["assessments"]["Compile admission"]
    assert "n/a (readiness unavailable); n/a;" in row, row


@then("the live status is passed on as received")
def live_status_unchanged(snapshot: dict, document: dict[str, object]) -> None:
    """Check that the derived counts are not written back into the live data."""
    assert snapshot["live"]["data"] == document, "live data stays as received"
