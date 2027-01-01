"""Show that hiding yesterday's lines never counts more restarts.

Histories are drawn as Lody's runner writes them, repeats of a waiting retry
included, and counted whole and then from a drawn day's start alone.
"""

import dataclasses
import typing as typ
from unittest import mock

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from test_sysdoctor_lody_restarts import _crash

import sysdoctor.lody_events as events_api
import sysdoctor.lody_restarts as restarts_api

if typ.TYPE_CHECKING:
    import collections.abc as cabc

type _Count = cabc.Callable[
    [cabc.Sequence[events_api.Event], float, restarts_api.Coverage],
    list[restarts_api.Restart],
]


def _crashed(at: float, delay: int, data: st.DataObject) -> list[events_api.Event]:
    """Publish a crash and repeat it as Lody's runner may."""
    first = _crash(at, delay)
    events = [first]
    if data.draw(st.booleans()):
        # While the retry timer pends.
        later = at + data.draw(st.floats(0, delay + 0.5))
        events.append(dataclasses.replace(first, at=later))
    if data.draw(st.booleans()):
        repeat = dataclasses.replace(first, at=at + delay + 0.5, is_repeat=True)
        events.append(repeat)
    return events


def _episode(kind: str, at: float, data: st.DataObject) -> list[events_api.Event]:
    """Write one thing that befalls a worker, and what follows it."""
    delay = data.draw(st.sampled_from([1, 4, 60]))
    spawned = events_api.WorkerSpawned(at + delay + 1)
    started = events_api.WorkerStarted(at + delay + 2)
    banner = [started] if data.draw(st.booleans()) else []
    replaced = [spawned, *banner]
    announced = events_api.HeapRestartAnnounced(at - 1)
    match kind:
        case "runner":
            return [events_api.RunnerStarted(at), started]
        case "crash":
            return [*_crashed(at, delay, data), *replaced]
        case "heap-crash":
            return [announced, *_crashed(at, delay, data), *replaced]
        case "heap":
            return [announced, spawned, started]
        case "remote":
            return [events_api.RestartRequested(at), *replaced]
    return [spawned, started]


_KINDS = st.sampled_from([
    "runner",
    "crash",
    "heap-crash",
    "heap",
    "remote",
    "silent",
])


def _check_lower_bound(count: _Count) -> None:
    """Require a scan without the earlier lines never to count more."""

    @settings(deadline=None, database=None, max_examples=400, derandomize=True)
    @given(data=st.data())
    def check(data: st.DataObject) -> None:
        """Compare the lines from a drawn day's start with all of them."""
        events: list[events_api.Event] = []
        at = 0.0
        for kind in data.draw(st.lists(_KINDS, min_size=1, max_size=5)):
            at += data.draw(st.sampled_from([2, 5, 30, 90, 3600]))
            episode = _episode(kind, at, data)
            events += episode
            at = max(event.at for event in episode)
        since = data.draw(st.sampled_from(events)).at + data.draw(
            st.sampled_from([-30, -2, -0.5, 0, 0.5, 2, 61])
        )
        later = [event for event in events if event.at >= since]
        partial = count(later, since, restarts_api.Coverage.PARTIAL)
        whole = count(events, since, restarts_api.Coverage.WHOLE)
        assert len(partial) <= len(whole), f"more than happened: {events} {since}"

    check()


def _count(
    events: cabc.Sequence[events_api.Event], since: float, seen: restarts_api.Coverage
) -> list[restarts_api.Restart]:
    """Count as the observation does."""
    is_partial = seen is restarts_api.Coverage.PARTIAL
    return restarts_api.find_restarts(events, since, is_partial=is_partial)


def test_a_partial_scan_never_counts_more_than_the_whole_scan() -> None:
    """A lower bound stays one when the earlier lines are hidden."""
    _check_lower_bound(_count)


def _count_ignoring_the_scan(
    events: cabc.Sequence[events_api.Event], since: float, seen: restarts_api.Coverage
) -> list[restarts_api.Restart]:
    """Count a partial scan as if it were whole."""
    del seen
    return restarts_api.find_restarts(events, since)


def _count_trusting_repeats(
    events: cabc.Sequence[events_api.Event], since: float, seen: restarts_api.Coverage
) -> list[restarts_api.Restart]:
    """Doubt the unexplained starts only, as before."""
    with mock.patch.object(
        events_api.RetryPublished, "earliest_original", lambda retry: retry.at
    ):
        return _count(events, since, seen)


@pytest.mark.parametrize("fault", [_count_ignoring_the_scan, _count_trusting_repeats])
def test_the_lower_bound_property_catches_a_faulty_rule(fault: _Count) -> None:
    """Plant each earlier rule."""
    with pytest.raises(AssertionError, match="more than happened"):
        _check_lower_bound(fault)
