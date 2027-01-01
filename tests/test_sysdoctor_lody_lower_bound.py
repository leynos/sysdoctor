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
    """Publish a crash, and repeat it while its retry timer pends.

    The timer may fire hours late, as after the machine has slept.
    """
    first = _crash(at, delay)
    fired = at + delay + data.draw(st.sampled_from([0, 2, 3600, 7200]))
    shares = data.draw(st.lists(st.floats(0, 1), max_size=2))
    repeats = [
        dataclasses.replace(first, at=at + share * (fired - at)) for share in shares
    ]
    return [first, *repeats, events_api.WorkerSpawned(fired + 1)]


def _episode(kind: str, at: float, data: st.DataObject) -> list[events_api.Event]:
    """Write one thing that befalls a worker, and what follows it."""
    delay = data.draw(st.sampled_from([1, 4, 60]))
    announced = events_api.HeapRestartAnnounced(at - 1)
    events: list[events_api.Event]
    match kind:
        case "runner":
            return [events_api.RunnerStarted(at), events_api.WorkerStarted(at + 2)]
        case "crash":
            events = _crashed(at, delay, data)
        case "heap-crash":
            events = [announced, *_crashed(at, delay, data)]
        case "heap":
            events = [announced, events_api.WorkerSpawned(at + 1)]
        case "remote":
            events = [
                events_api.RestartRequested(at),
                events_api.WorkerSpawned(at + 1),
            ]
        case _:
            events = [events_api.WorkerSpawned(at)]
    # A replacement may go before its banner, which an announced one writes.
    if kind not in {"crash", "remote"} or data.draw(st.booleans()):
        events.append(events_api.WorkerStarted(events[-1].at + 1))
    return events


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


type _Trust = cabc.Callable[[float, int | None, float], bool]


def _trusting(certain: _Trust) -> _Count:
    """Count as before, taking the retries that ``certain`` admits as dated."""
    published = restarts_api._History._published

    def count(
        events: cabc.Sequence[events_api.Event],
        since: float,
        seen: restarts_api.Coverage,
    ) -> list[restarts_api.Restart]:
        """Read with the faulty rule in place of the doubt."""

        def faulty(
            history: restarts_api._History,
            at: float,
            cause: events_api.ExitCause,
            delay: int | None,
        ) -> None:
            """Count this retry if the faulty rule is sure of it."""
            witnessed = history.has_witness or certain(at, delay, since)
            with mock.patch.object(history, "has_witness", witnessed):
                published(history, at, cause, delay)

        with mock.patch.object(restarts_api._History, "_published", faulty):
            return _count(events, since, seen)

    return count


def _every_retry(_at: float, _delay: int | None, _since: float) -> bool:
    """Doubt the unexplained starts only."""
    return True


def _older_than_its_wait(at: float, delay: int | None, since: float) -> bool:
    """Take a timer to fire within a second of its time."""
    return at - (delay or 60) - 1 >= since


@pytest.mark.parametrize(
    "fault",
    [
        _count_ignoring_the_scan,
        _trusting(_every_retry),
        _trusting(_older_than_its_wait),
    ],
    ids=["no-rule", "every-retry", "timed"],
)
def test_the_lower_bound_property_catches_a_faulty_rule(fault: _Count) -> None:
    """Plant each earlier rule."""
    with pytest.raises(AssertionError, match="more than happened"):
        _check_lower_bound(fault)
