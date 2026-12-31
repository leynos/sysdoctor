"""Qualify restart causes and counts by the evidence that was readable.

Kill evidence comes from the cgroup counter and the unit journal; restarts
come from Lody's logs. Each can be missing without the others.
"""

import typing as typ

import pytest
from test_sysdoctor_lody_instance import (
    CRASH,
    NOW,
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

if typ.TYPE_CHECKING:
    from pathlib import Path

__all__ = ["fixed_clock", "restored_zone"]

pytestmark = pytest.mark.usefixtures(fixed_clock.__name__)


@pytest.mark.parametrize(
    ("offset", "cause"),
    [
        pytest.param(-5, "signal", id="before-the-window"),
        pytest.param(1, "OOM kill", id="inside-the-window"),
        pytest.param(9, "OOM kill", id="logged-just-after"),
        pytest.param(30, "signal", id="long-after"),
    ],
)
def test_a_rise_in_the_cgroup_counter_only_explains_crashes_near_its_window(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, offset: int, cause: str
) -> None:
    """A kill seen inside the window cannot have caused an earlier crash."""
    window = (NOW - 100, NOW - 97)
    crash = window[0] + offset
    _logs(monkeypatch, tmp_path, _line(crash, CRASH.format("signal")))
    _journal(monkeypatch)
    observed = _observe(_tree(tmp_path, crash + 1), rose=window)
    assert [item.cause for item in observed.restarts or ()] == [cause], (
        "the counter covers only crashes that the window's kill could explain"
    )


def test_a_failed_journal_probe_is_stated(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Missing kill evidence must not read as proof of another cause."""
    _logs(monkeypatch, tmp_path, _line(_utc(8, 12, 0), CRASH.format("signal")))
    _journal(monkeypatch, failed=True)
    row = instance_api.render(_observe(_tree(tmp_path)))
    assert "13:00 signal; OOM journal unavailable)" in row, "the gap is named"


def _observe_beside_a_corrupt_archive(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *lines: str
) -> instance_api.Instance:
    """Observe with one unreadable archive and, given lines, one readable log."""
    _logs(monkeypatch, tmp_path, *lines)
    (tmp_path / ".lody" / "logs" / "2026-12-07.log.gz").write_bytes(b"not gzip")
    if not lines:
        (tmp_path / ".lody" / "logs" / "2026-12-08.log").unlink()
    _journal(monkeypatch)
    return _observe(_tree(tmp_path))


def test_unreadable_logs_are_not_an_empty_restart_list(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A failed read leaves restarts unknown in the row and in JSON."""
    observed = _observe_beside_a_corrupt_archive(monkeypatch, tmp_path)
    assert "restarts today unavailable" in instance_api.render(observed), (
        "the failure shows in the row"
    )
    assert instance_api.as_json(observed)["worker"]["restarts"] is None, (
        "JSON must not report an empty list"
    )


def test_a_partly_read_log_gives_a_lower_bound(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An unreadable archive means restarts may be missing."""
    crash = _line(_utc(8, 12, 0), CRASH.format("1"))
    observed = _observe_beside_a_corrupt_archive(monkeypatch, tmp_path, crash)
    assert "(at least 1 restart today: " in instance_api.render(observed), (
        "a partial scan cannot give an exact count"
    )
    assert instance_api.as_json(observed)["worker"]["restarts_complete"] is False, (
        "JSON marks the list incomplete"
    )
