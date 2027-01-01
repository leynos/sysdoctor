"""Read a unit's printed start time, across a clock change."""

import datetime as dt
import time
import typing as typ

import pytest

import sysdoctor.units as unit_api

if typ.TYPE_CHECKING:
    import collections.abc as cabc


@pytest.fixture
def summer_time(monkeypatch: pytest.MonkeyPatch) -> cabc.Iterator[None]:
    """Use a zone whose clocks go back at 03:00 on the last Sunday of October."""
    monkeypatch.setenv("TZ", "CET-1CEST,M3.5.0,M10.5.0/3")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.parametrize(
    ("zone", "utc_hour"), [("CEST", 0), ("CET", 1)], ids=["summer", "standard"]
)
@pytest.mark.usefixtures(summer_time.__name__)
def test_the_zones_name_settles_a_repeated_hour(zone: str, utc_hour: int) -> None:
    """02:30 happens twice on that night, an hour apart."""
    expected = dt.datetime(2026, 10, 25, utc_hour, 30, tzinfo=dt.UTC).timestamp()
    assert unit_api.timestamp(f"Sun 2026-10-25 02:30:00 {zone}") == expected, zone


@pytest.mark.parametrize(
    "text",
    [
        "",
        "n/a",
        "not a time",
        "Sun 2026-10-25 02:30:00",
        "Sun 2026-13-25 02:30:00 CET",
        "Sun 2026-10-25 02:30:00 CET extra",
    ],
)
def test_text_that_holds_no_time_gives_none(text: str) -> None:
    """A unit that reports nothing usable has no start."""
    assert unit_api.timestamp(text) is None, text
