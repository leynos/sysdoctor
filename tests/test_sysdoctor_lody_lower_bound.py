"""Show that hiding yesterday's lines never counts more restarts.

Histories are drawn as Lody's runner writes them, repeats of a waiting retry
included, and counted whole and then from a drawn day's start alone. Then any
of the lines may sit in a log that was not read: every restart listed from
what is left must be a replacement that the scan of all the lines counts too,
and no replacement may be listed twice.
"""

import collections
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


def _lines(kind: str, at: float, data: st.DataObject) -> list[events_api.Event]:
    """Write what the runner and the old worker log as one goes."""
    delay = data.draw(st.sampled_from([1, 4, 60]))
    announced = events_api.HeapRestartAnnounced(at - 1)
    events: list[events_api.Event]
    match kind:
        case "runner":
            # Preparing the first launch may fail and be retried for a while.
            first = at + data.draw(st.sampled_from([2, 90]))
            return [events_api.RunnerStarted(at), events_api.WorkerStarted(first)]
        case "fatal":
            stopped = events_api.FatalPublished(at, events_api.ExitStatus(1))
            again = data.draw(st.lists(st.sampled_from([1, 3600]), max_size=1))
            events = [
                stopped,
                *(dataclasses.replace(stopped, at=at + d) for d in again),
            ]
            events.append(events_api.WorkerSpawned(events[-1].at + 1800))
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
    return events


def _episode(
    kind: str, at: float, data: st.DataObject, *, is_silent_next: bool = False
) -> list[events_api.Event]:
    """Write one thing that befalls a worker, and what follows it."""
    events = _lines(kind, at, data)
    # A replacement may go before its banner, which an announced one writes, but
    # not one that nothing else reports: no report would then say that it ran.
    may_go = kind in {"crash", "remote", "fatal"} and not is_silent_next
    is_written = not may_go or data.draw(st.booleans())
    if kind != "runner" and is_written:
        events.append(events_api.WorkerStarted(events[-1].at + 1))
    return events


_KINDS = st.sampled_from([
    "runner",
    "crash",
    "heap-crash",
    "heap",
    "remote",
    "fatal",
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


@dataclasses.dataclass(frozen=True, slots=True)
class _Story:
    """Lines in order, the replacement of each, and the daemon now running."""

    events: list[events_api.Event]
    replacements: dict[float, int]
    launched: float | None


def _story(data: st.DataObject) -> _Story:
    """Draw a history of one worker after another."""
    kinds = data.draw(st.lists(_KINDS, min_size=1, max_size=5))
    story = _Story([], {}, None)
    at, launched = 1000.0, 900.0
    for number, kind in enumerate(kinds):
        at += data.draw(st.sampled_from([2, 5, 30, 90, 3600]))
        silent_next = kinds[number + 1 : number + 2] == ["silent"]
        episode = _episode(kind, at, data, is_silent_next=silent_next)
        if kind == "runner":
            launched = at - 1
        story.events.extend(episode)
        story.replacements.update((event.at, number) for event in episode)
        at = max(event.at for event in episode)
    stopped = data.draw(st.booleans())
    return dataclasses.replace(story, launched=None if stopped else launched)


def _check_hidden_lines(examples: int) -> None:
    """Require every restart listed from part of the lines to count in all."""

    @settings(deadline=None, database=None, max_examples=examples, derandomize=True)
    @given(data=st.data())
    def check(data: st.DataObject) -> None:
        """Hide some lines and compare what is listed with the whole scan."""
        story = _story(data)
        size = len(story.events)
        hidden = data.draw(st.lists(st.booleans(), min_size=size, max_size=size))
        left = [e for e, gone in zip(story.events, hidden, strict=True) if not gone]
        since = data.draw(st.sampled_from(story.events)).at + data.draw(
            st.sampled_from([-30, -2, -0.5, 0, 0.5, 2, 61])
        )

        def listed(
            events: cabc.Sequence[events_api.Event], *, is_partial: bool
        ) -> collections.Counter[int]:
            """Name the replacements that a scan of these lines lists."""
            found = restarts_api.find_restarts(
                events, since, story.launched, is_partial=is_partial
            )
            return collections.Counter(story.replacements[r.at] for r in found)

        partial = listed(left, is_partial=True)
        whole = listed(story.events, is_partial=False)
        assert partial <= collections.Counter(set(whole)), (
            f"not in the whole scan: {story} {left} {since}"
        )

    check()


def test_a_partial_scan_lists_only_what_the_whole_scan_counts() -> None:
    """Whichever lines are hidden, the partial list is part of the whole one."""
    _check_hidden_lines(examples=1500)


def test_the_property_catches_a_start_listed_without_evidence() -> None:
    """Plant the earlier rule: any unexplained start after a line of today."""
    with (
        mock.patch.object(restarts_api._History, "_is_replacement", return_value=True),
        pytest.raises(AssertionError, match="not in the whole scan"),
    ):
        _check_hidden_lines(examples=1500)


@pytest.mark.parametrize(
    ("earlier", "listed"),
    [
        pytest.param(events_api.WorkerStarted(50.0), 0, id="of-an-earlier-daemon"),
        pytest.param(events_api.WorkerSpawned(101.0), 0, id="a-spawn-alone"),
        pytest.param(events_api.WorkerStarted(102.0), 1, id="of-this-daemon"),
        pytest.param(events_api.HeapRestartAnnounced(102.0), 1, id="announced"),
    ],
)
def test_a_partial_scan_lists_a_start_after_a_worker_of_this_daemon(
    earlier: events_api.Event, listed: int
) -> None:
    """The daemon began at 100: only its own worker shows a replacement."""
    events = [events_api.WorkerSpawned(10.0), earlier, events_api.WorkerStarted(500.0)]
    found = restarts_api.find_restarts(events, 0.0, 100.0, is_partial=True)
    assert len(found) == listed, found
