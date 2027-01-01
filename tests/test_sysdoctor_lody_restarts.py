"""Hold the restart rules to typed events and explicit times, with no logs."""

import math

import pytest

import sysdoctor.lody_events as events_api
import sysdoctor.lody_kills as kills_api
import sysdoctor.lody_restarts as restarts_api

DAY = 1_000.0
DAEMON = 2_000.0
WORKER = DAEMON + 1
REPORT = "Worker crashed with exit code 1; retrying in 1s"


def _crash(at: float) -> events_api.WorkerExited:
    """Report the same crash, in the runner's words, at this moment."""
    return events_api.WorkerExited(at, events_api.ExitCode("1"), REPORT)


@pytest.mark.parametrize(
    ("events", "count"),
    [
        pytest.param((_crash(10), _crash(11), _crash(12)), 1, id="published-again"),
        pytest.param(
            (_crash(10), events_api.WorkerSpawned(11), _crash(12)),
            2,
            id="a-replacement-was-spawned",
        ),
        pytest.param(
            (_crash(10), events_api.WorkerStarted(11), _crash(12)),
            2,
            id="a-worker-started",
        ),
        pytest.param((events_api.HeapRestartAnnounced(10), _crash(11)), 1, id="heap"),
    ],
)
def test_a_report_counts_again_only_after_another_worker(
    events: tuple[events_api.Event, ...], count: int
) -> None:
    """The runner repeats a waiting retry; only a new worker can exit again."""
    assert len(restarts_api.find_restarts(events, 0.0)) == count, events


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


_TWICE = kills_api.JournalRead(notices=(100.0, 200.0))


@pytest.mark.parametrize(
    ("read", "check", "expected"),
    [
        pytest.param(None, None, ([], "UNAVAILABLE"), id="failed-read"),
        pytest.param(
            kills_api.JournalRead(notices=(100.0,)),
            None,
            ([100.0], "NONE"),
            id="one-notice",
        ),
        pytest.param(
            kills_api.JournalRead((100.0, 200.0), (99.5,), has_reload_record=True),
            None,
            ([200.0], "NONE"),
            id="an-echo-dropped",
        ),
        pytest.param(
            _TWICE, kills_api.ReloadCheck.FOUND, ([100.0, 200.0], "NONE"), id="found"
        ),
        pytest.param(
            _TWICE,
            kills_api.ReloadCheck.NOT_FOUND,
            ([], "NO_RELOAD_RECORD"),
            id="not-found",
        ),
        pytest.param(
            _TWICE,
            kills_api.ReloadCheck.FAILED,
            ([], "CHECK_FAILED"),
            id="check-failed",
        ),
        pytest.param(_TWICE, None, ([], "CHECK_FAILED"), id="check-not-made"),
        pytest.param(
            kills_api.JournalRead(notices=(100.0,), cut_before=99.5),
            None,
            ([], "INCOMPLETE"),
            id="full-read",
        ),
    ],
)
def test_what_the_journal_can_show(
    read: kills_api.JournalRead | None,
    check: kills_api.ReloadCheck | None,
    expected: tuple[list[float], str],
) -> None:
    """A notice names a kill only when it cannot be a reload's repeat."""
    kills, gap = kills_api.weigh_journal(read, check)
    assert (kills, gap.name) == expected, (read, check)
