"""Hold the restart rules to typed events and explicit times, with no logs."""

import dataclasses
import math
import typing as typ

import pytest

import sysdoctor.lody_events as events_api
import sysdoctor.lody_kills as kills_api
import sysdoctor.lody_oom as oom_api
import sysdoctor.lody_restarts as restarts_api

if typ.TYPE_CHECKING:
    import collections.abc as cabc

DAY = 1_000.0
DAEMON = 2_000.0
WORKER = DAEMON + 1


def _crash(at: float, delay: int = 1, status: int = 1) -> events_api.RetryPublished:
    """Publish a waiting retry of a crashed worker at this moment."""
    return events_api.RetryPublished(at, events_api.ExitStatus(status), delay)


# Each history of publications and what is between them, with its restart count.
PUBLICATIONS = {
    "published-again": ((_crash(10), _crash(11), _crash(12)), 1),
    "a-replacement-was-spawned": (
        (_crash(10), events_api.WorkerSpawned(11), _crash(12)),
        2,
    ),
    "a-worker-started": ((_crash(10), events_api.WorkerStarted(11), _crash(12)), 2),
    "a-restart-was-requested": (
        (_crash(10), events_api.RestartRequested(11), _crash(12)),
        3,
    ),
    # A spawn line can be missing from the logs; the retry still tells them apart.
    "another-delay": ((_crash(10), _crash(11, delay=2)), 2),
    "another-status": ((_crash(10), _crash(11, status=2)), 2),
    "heap": ((events_api.HeapRestartAnnounced(10), _crash(11)), 1),
}

type _Find = cabc.Callable[
    [cabc.Sequence[events_api.Event], float], list[restarts_api.Restart]
]


def _check_publications(find: _Find) -> None:
    """Require one restart for each exit, however often it is published."""
    for name, (events, count) in PUBLICATIONS.items():
        assert len(find(events, 0.0)) == count, f"wrong count: {name}"


def test_a_publication_counts_again_only_for_another_exit() -> None:
    """The runner repeats a waiting retry; only a new worker can exit again."""
    _check_publications(restarts_api.find_restarts)


def _forget_the_delay(event: events_api.Event) -> events_api.Event | None:
    """Compare retries by their cause alone."""
    if isinstance(event, events_api.RetryPublished):
        return dataclasses.replace(event, delay=None)
    return event


def _miss_the_spawns(event: events_api.Event) -> events_api.Event | None:
    """Never learn that another worker was launched."""
    return None if isinstance(event, events_api.WorkerSpawned) else event


def _count_every_publication(event: events_api.Event) -> events_api.Event | None:
    """Make each publication look like a new retry."""
    if isinstance(event, events_api.RetryPublished):
        return dataclasses.replace(event, delay=int(event.at))
    return event


@pytest.mark.parametrize(
    ("fault", "case"),
    [
        (_forget_the_delay, "another-delay"),
        (_miss_the_spawns, "a-replacement-was-spawned"),
        (_count_every_publication, "published-again"),
    ],
)
def test_the_publication_cases_catch_a_faulty_repeat_rule(
    fault: cabc.Callable[[events_api.Event], events_api.Event | None], case: str
) -> None:
    """Plant each way of getting the repeat rule wrong."""

    def faulty(
        events: cabc.Sequence[events_api.Event], since: float
    ) -> list[restarts_api.Restart]:
        """Read the events as the faulty rule would see them."""
        seen = [kept for event in events if (kept := fault(event))]
        return restarts_api.find_restarts(seen, since)

    with pytest.raises(AssertionError, match=f"wrong count: {case}"):
        _check_publications(faulty)


def test_events_are_read_in_the_order_they_happened() -> None:
    """Logs are read file by file, so the events may arrive out of order."""
    events = (_crash(12), events_api.HeapRestartAnnounced(10))
    assert restarts_api.find_restarts(events, 0.0) == [
        restarts_api.Restart(12, events_api.Cause.HEAP_BUDGET)
    ], "the announcement came first"


@pytest.mark.parametrize(
    ("times", "restarts", "expected"),
    [
        pytest.param((DAEMON, WORKER), (), True, id="launched"),
        pytest.param((None, WORKER), (), False, id="no-daemon-start"),
        pytest.param((DAEMON, None), (), False, id="no-worker-start"),
        pytest.param((DAEMON, WORKER), None, False, id="restarts-not-all-known"),
        pytest.param((DAY - 1, DAY), (), False, id="daemon-started-before-today"),
        pytest.param((DAEMON, DAEMON + 61), (), False, id="started-later"),
        pytest.param(
            (DAEMON, WORKER),
            (restarts_api.Restart(DAEMON + 30, events_api.Cause.UNKNOWN),),
            False,
            id="replaced-since",
        ),
        pytest.param(
            (DAEMON, WORKER),
            (restarts_api.Restart(DAEMON - 30, events_api.Cause.UNKNOWN),),
            True,
            id="only-the-daemon-before-was-replaced",
        ),
    ],
)
def test_the_first_worker_rule(
    times: tuple[float | None, float | None],
    restarts: tuple[restarts_api.Restart, ...] | None,
    *,
    expected: bool,
) -> None:
    """Every doubt leaves the worker's own start time to be shown."""
    daemon, worker = times
    shown = restarts_api.infers_first_worker(daemon, worker, restarts, DAY)
    assert shown is expected, (times, restarts)


@pytest.mark.parametrize(
    ("pass_over", "expected"),
    [
        pytest.param((DAY, False), "WHOLE", id="a-log-for-today"),
        pytest.param((DAY, True), "PARTIAL", id="something-unread"),
        pytest.param((DAY - 1, False), "NONE", id="only-an-older-log"),
        pytest.param((-math.inf, True), "NONE", id="no-log-read"),
    ],
)
def test_what_a_pass_over_the_logs_can_show(
    pass_over: tuple[float, bool], expected: str
) -> None:
    """No log for today outweighs a partial read."""
    newest, missed = pass_over
    assert restarts_api.coverage(newest, DAY, missed=missed).name == expected, pass_over


_TWICE = kills_api.NoticeHistory(notices=(100.0, 200.0))


@pytest.mark.parametrize(
    ("read", "check", "expected"),
    [
        pytest.param(None, None, ([], "UNAVAILABLE"), id="failed-read"),
        pytest.param(
            kills_api.NoticeHistory(notices=(100.0,)),
            None,
            ([100.0], "NONE"),
            id="one-notice",
        ),
        pytest.param(
            kills_api.NoticeHistory((100.0, 200.0), (99.5,), shows_reloads=True),
            None,
            ([200.0], "NONE"),
            id="an-echo-dropped",
        ),
        pytest.param(
            _TWICE,
            kills_api.ReloadVisibility.SHOWN,
            ([100.0, 200.0], "NONE"),
            id="found",
        ),
        pytest.param(
            _TWICE,
            kills_api.ReloadVisibility.ABSENT,
            ([], "NO_RELOAD_RECORD"),
            id="not-found",
        ),
        pytest.param(
            _TWICE,
            kills_api.ReloadVisibility.UNKNOWN,
            ([], "CHECK_FAILED"),
            id="check-failed",
        ),
        pytest.param(_TWICE, None, ([], "CHECK_FAILED"), id="check-not-made"),
        pytest.param(
            kills_api.NoticeHistory(notices=(100.0,), complete_from=99.5),
            None,
            ([], "INCOMPLETE"),
            id="cut-read-is-incomplete",
        ),
    ],
)
def test_what_the_journal_can_show(
    read: kills_api.NoticeHistory | None,
    check: kills_api.ReloadVisibility | None,
    expected: tuple[list[float], str],
) -> None:
    """A notice names a kill only when it cannot be a reload's repeat."""
    kills, gap = kills_api.weigh_journal(read, check)
    assert (kills, gap.name) == expected, (read, check)


def test_a_restart_asked_for_while_the_heap_drains_keeps_its_cause() -> None:
    """A heap restart ends in a crash report, so a request is a request."""
    events = (
        events_api.HeapRestartAnnounced(10),
        events_api.RestartRequested(20),
        events_api.WorkerStarted(21),
    )
    assert restarts_api.find_restarts(events, 0.0) == [
        restarts_api.Restart(20, events_api.Cause.REMOTE_RESTART)
    ], "one restart, and the request names it"


_ONE = (restarts_api.Restart(5.0, events_api.Cause.UNKNOWN),)


@pytest.mark.parametrize(
    ("seen", "expected"),
    [
        pytest.param("NONE", (None, False, None), id="unavailable"),
        pytest.param("PARTIAL", (_ONE, True, None), id="partial"),
        pytest.param("WHOLE", (_ONE, False, _ONE), id="complete"),
    ],
)
def test_what_may_be_shown_of_a_days_restarts(
    seen: str,
    expected: tuple[
        tuple[restarts_api.Restart, ...] | None,
        bool,
        tuple[restarts_api.Restart, ...] | None,
    ],
) -> None:
    """Only a whole pass gives a count that is exact and rules restarts out."""
    shown = restarts_api.shown(restarts_api.Coverage[seen], _ONE)
    assert (shown.listed, shown.is_partial, shown.complete) == expected, seen


@pytest.mark.parametrize(
    ("gap", "expected"),
    [(restarts_api.LAUNCH_SECONDS, True), (restarts_api.LAUNCH_SECONDS + 0.5, False)],
    ids=["at-the-limit", "past-it"],
)
def test_the_launch_window_includes_its_edge(gap: float, *, expected: bool) -> None:
    """A worker that started exactly the limit after the daemon is its launch."""
    shown = restarts_api.infers_first_worker(DAEMON, DAEMON + gap, (), DAY)
    assert shown is expected, gap


@pytest.mark.parametrize(
    ("offset", "cause"),
    [
        pytest.param(-oom_api.OOM_LAG_SECONDS, "OOM_KILL", id="lag-edge"),
        pytest.param(-oom_api.OOM_LAG_SECONDS - 0.5, "SIGNAL", id="past-lag"),
        pytest.param(oom_api.OOM_LEAD_SECONDS, "OOM_KILL", id="lead-edge"),
        pytest.param(oom_api.OOM_LEAD_SECONDS + 0.5, "SIGNAL", id="past-lead"),
    ],
)
def test_a_kill_explains_a_crash_up_to_each_edge(offset: float, cause: str) -> None:
    """``offset`` is how long after the journalled kill the crash was logged."""
    crash = restarts_api.Restart(100.0 + offset, events_api.Cause.SIGNAL)
    evidence = oom_api.OomEvidence(kills=(100.0,))
    (labelled,) = oom_api.attribute([crash], evidence)
    assert isinstance(labelled.cause, events_api.Cause), labelled
    assert labelled.cause.name == cause, offset
