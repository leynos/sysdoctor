"""Count only what is certainly today's when the logs were partly read.

The day before is an archive that either cannot be read or records the crash,
so a line just after midnight may belong to the worker that went yesterday.
"""

import gzip
import itertools
import typing as typ

import pytest
from test_sysdoctor_lody_instance import (
    CRASH,
    HEAP,
    SPAWNED,
    STARTED,
    _journal,
    _line,
    _logs,
    _observe,
    _tree,
    _utc,
    fixed_clock,
    restored_zone,
)

import sysdoctor.lody_instance as instance_api
import sysdoctor.lody_report as report_api

if typ.TYPE_CHECKING:
    from pathlib import Path

__all__ = ["fixed_clock", "restored_zone"]

pytestmark = pytest.mark.usefixtures(fixed_clock.__name__)

# 00:00:30 local: the replacement of a worker that went just before midnight.
AFTER_MIDNIGHT = _utc(7, 23, 0, 30)
BEFORE_MIDNIGHT = _utc(7, 22, 59, 59)
# 00:00:03 local.
JUST_AFTER = _utc(7, 23, 0, 3)
REPEAT = "[daemon-runner] [{}] Worker crashed with exit code 1; retrying in 4s"
WAITING = REPEAT.format("reconnecting")
REMOTE = "[daemon-runner] Worker requested remote restart; respawning."


def _observe_over_midnight(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    today: tuple[tuple[float, str], ...],
    yesterday: bytes,
) -> instance_api.Instance:
    """Observe with these lines today and this archive for the day before."""
    _logs(tmp_path, *itertools.starmap(_line, today))
    (tmp_path / ".lody" / "logs" / "2026-12-07.log.gz").write_bytes(yesterday)
    _journal(monkeypatch)
    return _observe(_tree(tmp_path))


@pytest.mark.parametrize(
    ("today", "count"),
    [
        pytest.param(
            ((AFTER_MIDNIGHT, STARTED),), "no restart seen", id="a-start-alone"
        ),
        pytest.param(
            ((AFTER_MIDNIGHT - 2, SPAWNED), (AFTER_MIDNIGHT, STARTED)),
            "no restart seen",
            id="a-start-and-its-spawn",
        ),
        pytest.param(
            ((BEFORE_MIDNIGHT - 5, HEAP), (AFTER_MIDNIGHT, STARTED)),
            "no restart seen",
            id="announced-yesterday",
        ),
        pytest.param(
            ((AFTER_MIDNIGHT, STARTED), (AFTER_MIDNIGHT + 60, STARTED)),
            "at least 1 restart",
            id="a-later-start",
        ),
        pytest.param(
            ((AFTER_MIDNIGHT - 5, CRASH.format("1")), (AFTER_MIDNIGHT, STARTED)),
            "no restart seen",
            id="a-crash-report-first",
        ),
        pytest.param(
            ((AFTER_MIDNIGHT - 20, STARTED), (AFTER_MIDNIGHT, WAITING)),
            "at least 1 restart",
            id="a-crash-after-a-line-of-today",
        ),
        pytest.param(
            ((_utc(8, 11, 0), REMOTE),),
            "at least 1 restart",
            id="a-remote-restart",
        ),
        pytest.param(((JUST_AFTER, WAITING),), "no restart seen", id="repeat"),
        # A timer fires late, after a suspend say, so its age has no bound.
        pytest.param(((_utc(8, 7, 0), WAITING),), "no restart seen", id="late-repeat"),
        pytest.param(
            (
                (JUST_AFTER, WAITING),
                (JUST_AFTER + 1, REPEAT.format("offline")),
                (JUST_AFTER + 2, SPAWNED),
                (JUST_AFTER + 3, STARTED),
            ),
            "no restart seen",
            id="repeat-and-its-replacement",
        ),
        pytest.param(
            ((AFTER_MIDNIGHT, REPEAT.format("offline")),),
            "no restart seen",
            id="offline-form",
        ),
        pytest.param(
            ((_utc(8, 11, 0), REPEAT.format("starting")),),
            "no restart seen",
            id="starting-form-at-noon",
        ),
        pytest.param(
            ((_utc(8, 11, 0), WAITING),), "no restart seen", id="crash-at-noon"
        ),
    ],
)
def test_a_partial_scan_counts_only_restarts_that_are_certainly_todays(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    today: tuple[tuple[float, str], ...],
    count: str,
) -> None:
    """A start that nothing of today precedes may replace yesterday's worker."""
    observed = _observe_over_midnight(monkeypatch, tmp_path, today, b"not gzip")
    row = report_api.render(observed)
    assert f"({count} today" in row, row
    if count == "no restart seen":
        assert "Lody logs only partly read" in row, row
    worker = report_api.as_json(observed)["worker"]
    assert len(worker["restarts"]) == int(count.startswith("at least")), worker
    assert worker["restarts_complete"] is False, "the list may be short"


@pytest.mark.parametrize(
    "today",
    [
        pytest.param(((AFTER_MIDNIGHT, STARTED),), id="start"),
        pytest.param(((JUST_AFTER, WAITING), (AFTER_MIDNIGHT, STARTED)), id="repeat"),
    ],
)
def test_a_restart_whose_crash_was_read_from_yesterday_is_not_todays(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    today: tuple[tuple[float, str], ...],
) -> None:
    """With the whole scan, the crash dates the restart to yesterday."""
    crash = _line(BEFORE_MIDNIGHT, WAITING)
    observed = _observe_over_midnight(
        monkeypatch, tmp_path, today, gzip.compress(f"{crash}\n".encode())
    )
    row = report_api.render(observed)
    assert "(0 restarts today)" in row, row
    assert report_api.as_json(observed)["worker"]["restarts"] == [], "none today"
