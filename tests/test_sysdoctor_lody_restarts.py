"""Hold the restart rules to typed events and explicit times, with no logs."""

import pytest

import sysdoctor.lody_restarts as restarts_api

DAY = 1_000.0
DAEMON = 2_000.0
WORKER = DAEMON + 1
REPORT = "Worker crashed with exit code 1; retrying in 1s"


def _crash(at: float) -> restarts_api.WorkerExited:
    """Report the same crash, in the runner's words, at this moment."""
    return restarts_api.WorkerExited(at, "exit code 1", REPORT)


@pytest.mark.parametrize(
    ("events", "count"),
    [
        pytest.param((_crash(10), _crash(11), _crash(12)), 1, id="published-again"),
        pytest.param(
            (_crash(10), restarts_api.WorkerSpawned(11), _crash(12)),
            2,
            id="a-replacement-was-spawned",
        ),
        pytest.param(
            (_crash(10), restarts_api.WorkerStarted(11), _crash(12)),
            2,
            id="a-worker-started",
        ),
        pytest.param((restarts_api.HeapRestartAnnounced(10), _crash(11)), 1, id="heap"),
    ],
)
def test_a_report_counts_again_only_after_another_worker(
    events: tuple[restarts_api.Event, ...], count: int
) -> None:
    """The runner repeats a waiting retry; only a new worker can exit again."""
    assert len(restarts_api.find_restarts(events, 0.0)) == count, events


def test_events_are_read_in_the_order_they_happened() -> None:
    """Logs are read file by file, so the events may arrive out of order."""
    events = (_crash(12), restarts_api.HeapRestartAnnounced(10))
    assert restarts_api.find_restarts(events, 0.0) == [
        restarts_api.Restart(12, restarts_api.HEAP_BUDGET)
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
            (restarts_api.Restart(DAEMON + 30, "signal"),),
            False,
            id="replaced-since",
        ),
        pytest.param(
            (DAEMON, WORKER),
            (restarts_api.Restart(DAEMON - 30, "signal"),),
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
    shown = restarts_api.started_with_daemon(daemon, worker, restarts, DAY)
    assert shown is expected, (times, restarts)
