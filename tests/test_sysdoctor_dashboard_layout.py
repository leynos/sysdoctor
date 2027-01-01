"""Keep related dashboard rows together and avoid repeating one filesystem."""

import argparse
import collections
import os
import types
import typing as typ

import pytest

import sysdoctor.command as command_api
import sysdoctor.dashboard as dashboard_api
import sysdoctor.lody_instance as instance_api
import sysdoctor.lody_restarts as restarts_api
import sysdoctor.rows as rows_api

if typ.TYPE_CHECKING:
    import collections.abc as cabc

OTHER = "/srv"
_INSTANCE = instance_api.Instance("unknown")
LODY_LABELS = ["Lody", "Lody memory", "Lody log signals", "Lody instance"]


# Stand-in for the figures ``shutil.disk_usage`` returns.
_Usage = collections.namedtuple("_Usage", ["total", "used", "free"])


def _devices(mapping: dict[str, int]) -> cabc.Callable[[str], os.stat_result]:
    """Build a stat stand-in that reports the given device for each path."""

    def stat(path: str) -> os.stat_result:
        """Return a status carrying the mapped ``st_dev``, or fail."""
        if path not in mapping:
            raise FileNotFoundError(path)
        fields = list(os.stat_result((0,) * 10))
        fields[2] = mapping[path]  # st_dev
        return os.stat_result(fields)

    return stat


def _usage(path: str) -> _Usage:
    """Report fixed figures whatever the path, so output is deterministic."""
    del path
    return _Usage(total=10 * 1024**3, used=3 * 1024**3, free=7 * 1024**3)


def test_a_path_on_the_root_filesystem_is_not_reported_twice() -> None:
    """A second path on an already reported device adds no row."""
    rows = rows_api.disk_rows(("/", OTHER), _devices({"/": 1, OTHER: 1}), _usage)
    assert [label for label, _ in rows] == ["Disk /"], (
        "both paths share a filesystem, so only the first is shown"
    )


def test_separate_filesystems_each_get_a_row() -> None:
    """Distinct devices are reported in the order the paths were given."""
    rows = rows_api.disk_rows(("/", OTHER), _devices({"/": 1, OTHER: 2}), _usage)
    assert rows == [
        ("Disk /", "7.0 GiB free; 30% used"),
        ("Disk /srv", "7.0 GiB free; 30% used"),
    ], "a separately mounted path keeps its own row and the df-style figures"


def test_an_unidentifiable_device_still_reports_the_path() -> None:
    """Failing to identify devices must not hide a filesystem."""
    rows = rows_api.disk_rows(("/", OTHER), _devices({}), _usage)
    assert [label for label, _ in rows] == ["Disk /", "Disk /srv"], (
        "without device evidence neither path is suppressed"
    )


def test_a_failed_usage_probe_reports_an_unavailable_row() -> None:
    """An unreadable filesystem is named, not dropped or raised."""

    def usage(path: str) -> _Usage:
        """Fail for one path and succeed for the other."""
        if path == OTHER:
            raise OSError(path)
        return _usage(path)

    rows = rows_api.disk_rows(("/", OTHER), _devices({"/": 1, OTHER: 2}), usage)
    assert rows[1] == ("Disk /srv", "Unavailable: filesystem probe failed"), (
        "the failing mount is named, not dropped"
    )
    assert rows[0][1].startswith("7.0 GiB free"), "the other mount is unaffected"


def _stub_probes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace every probe that would read the host with a fixed answer."""
    monkeypatch.setattr(
        dashboard_api.host_api, "sample", lambda: {"cpu": [], "vm": {}, "time": 0.0}
    )
    monkeypatch.setattr(dashboard_api.mold_api, "mold_sample", lambda _window: "mold")
    monkeypatch.setattr(dashboard_api.host_api, "services", lambda _timeout: {})
    monkeypatch.setattr(dashboard_api.procfs_api, "read", lambda _path: "")
    monkeypatch.setattr(rows_api.lody_api, "lody_memory", lambda _unit, _timeout: "mem")
    monkeypatch.setattr(
        rows_api.activity_api, "log_activity", lambda _window: "signals"
    )
    monkeypatch.setattr(
        rows_api.agents_api, "agent_rows", lambda: [("Claude agents", "")]
    )
    monkeypatch.setattr(rows_api.activity_api, "indexing", lambda _timeout: "indexing")
    monkeypatch.setattr(
        rows_api.activity_api, "cleanup_activity", lambda _timeout: "cleanup"
    )
    monkeypatch.setattr(rows_api.companions_api, "cargo_locks", lambda _cache: "cargo")
    monkeypatch.setattr(rows_api.host_api, "cleanup_health", lambda _units: "rust")
    monkeypatch.setattr(rows_api, "disk_rows", lambda: [("Disk /", "free")])
    monkeypatch.setattr(rows_api, "pressure_text", lambda: "pressure")
    monkeypatch.setattr(dashboard_api, "_lody_instance", lambda *_args: _INSTANCE)
    monkeypatch.setattr(
        dashboard_api.report_api, "as_json", lambda _seen: {"daemon_started": None}
    )


def test_the_dashboard_places_every_lody_row_straight_after_the_host_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The assembled dashboard keeps the four Lody rows contiguous and early."""
    _stub_probes(monkeypatch)
    args = argparse.Namespace(sample=0.05, timeout=1.0, log_window=5.0)
    rows, lody = dashboard_api.dashboard(
        args, {}, {"assessments": {"Compile admission": "ok"}}
    )
    labels = [label for label, _ in rows]
    start = labels.index("Lody")
    assert labels[:start] == ["Host memory", "Swap", "CPU"], "host rows come first"
    assert labels[start : start + 4] == LODY_LABELS, (
        "moving the Lody rows back to the bottom would split this group"
    )
    assert labels[-2:] == ["Disk /", "Pressure metrics"], "disk and pressure close"
    assert dict(rows)["Lody log signals"] == "signals", "the probe feeds its row"
    assert lody == {"daemon_started": None}, "the JSON facts come with the rows"


def test_the_lody_instance_row_reports_the_unit_start_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The grouped instance row keeps the unit's start timestamp."""
    _stub_probes(monkeypatch)
    unit = {
        "ActiveState": "active",
        "ExecMainStartTimestamp": "Mon 2026-11-23 10:00:00 UTC",
    }
    inputs = rows_api.DashboardInputs(
        argparse.Namespace(timeout=1.0, log_window=5.0),
        {command_api.UNITS[0]: unit},
        {},
        {"assessments": {}},
        "",
        instance_api.Instance(
            "Mon 2026-11-23 10:00:00 UTC",
            worker=200,
            restarts=(restarts_api.Restart(0.0, "heap budget"),),
        ),
    )
    rows = dict(rows_api.lody_rows(inputs))
    assert rows["Lody instance"].startswith(
        "daemon started Mon 2026-11-23 10:00:00 UTC;"
    ), "the instance row keeps the unit's start time"
    assert "(1 restart today: " in rows["Lody instance"], (
        "the row renders the observation it was given"
    )
    assert "heap budget)" in rows["Lody instance"], "with its cause"


@pytest.mark.parametrize(
    ("after", "window"), [(2, (100.0, 160.0)), (1, None)], ids=["rose", "unchanged"]
)
def test_the_oom_window_runs_from_the_first_counter_read_to_the_second(
    monkeypatch: pytest.MonkeyPatch,
    after: int,
    window: tuple[float, float] | None,
) -> None:
    """Attribution gets both ends of the window, and only when the count rose."""
    real_observation = dashboard_api._lody_instance
    _stub_probes(monkeypatch)
    monkeypatch.setattr(dashboard_api, "_lody_instance", real_observation)
    seen: list[tuple[float, float] | None] = []
    counts = iter([1, after])
    clock = [100.0]

    def read_counter(_unit: dict[str, str]) -> int:
        """Return the next scripted count."""
        return next(counts)

    def sample(_seconds: float) -> str:
        """Let the sampling window take a minute."""
        clock[0] = 160.0
        return ""

    def observe(
        _unit: dict[str, str],
        _timeout: float,
        _sources: instance_api.Sources,
        rose_during: tuple[float, float] | None,
    ) -> instance_api.Instance:
        """Record the window the dashboard passes on."""
        seen.append(rose_during)
        return _INSTANCE

    monkeypatch.setattr(dashboard_api.instance_api, "oom_kills", read_counter)
    monkeypatch.setattr(dashboard_api.instance_api, "observe", observe)
    monkeypatch.setattr(dashboard_api.mold_api, "mold_sample", sample)
    # The dashboard's own clock, not the ``time`` module that others share.
    fixed = types.SimpleNamespace(time=lambda: clock[0])
    monkeypatch.setattr(dashboard_api, "time", fixed)
    args = argparse.Namespace(sample=0.05, timeout=1.0, log_window=5.0)
    dashboard_api.dashboard(args, {}, {"assessments": {}})
    assert seen == [window], "the window brackets the dashboard's sample"
