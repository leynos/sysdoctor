"""Keep related dashboard rows together and avoid repeating one filesystem."""

import argparse
import collections
import os
import typing as typ

import pytest

import sysdoctor.command as command_api
import sysdoctor.dashboard as dashboard_api
import sysdoctor.lody_events as events_api
import sysdoctor.lody_instance as instance_api
import sysdoctor.lody_restarts as restarts_api
import sysdoctor.rows as rows_api

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

OTHER = "/srv"
_INSTANCE = instance_api.Instance()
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


# The Lody ports, which need no patching.
_NO_COUNTER = instance_api.Counter(clock=lambda: 0.0, oom_kills=lambda _unit: None)


def _observed(_unit: dict[str, str], _moment: object) -> instance_api.Instance:
    """Give the fixed observation."""
    return _INSTANCE


def test_the_dashboard_places_every_lody_row_straight_after_the_host_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The assembled dashboard keeps the four Lody rows contiguous and early."""
    _stub_probes(monkeypatch)
    args = argparse.Namespace(sample=0.05, timeout=1.0, log_window=5.0)
    snapshots = dashboard_api.Snapshots(
        {}, {"assessments": {"Compile admission": "ok"}}
    )
    rows, lody = dashboard_api.dashboard(args, snapshots, _NO_COUNTER, _observed)
    labels = [label for label, _ in rows]
    start = labels.index("Lody")
    assert labels[:start] == ["Host memory", "Swap", "CPU"], "host rows come first"
    assert labels[start : start + 4] == LODY_LABELS, (
        "moving the Lody rows back to the bottom would split this group"
    )
    assert labels[-2:] == ["Disk /", "Pressure metrics"], "disk and pressure close"
    after = labels.index("Cleanup activity") + 1
    assert labels[after : after + 2] == ["Scratch sweep", "uv cache prune"], (
        "the timer rows reach the table and JSON beside the other cleanup"
    )
    assert dict(rows)["uv cache prune"].startswith("Unavailable: "), (
        "with no unit properties the row says so"
    )
    assert dict(rows)["Lody log signals"] == "signals", "the probe feeds its row"
    assert lody is _INSTANCE, "the observation comes with the rows"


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
            restarts=(restarts_api.Restart(0.0, events_api.Cause.HEAP_BUDGET),),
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
    ("reads", "window"),
    [
        ((1, 2), (100.0, 160.0)),
        ((1, 1), None),
        ((None, 2), None),
        ((1, None), None),
    ],
    ids=["rose", "unchanged", "no-first-read", "no-second-read"],
)
def test_the_oom_window_runs_from_the_first_counter_read_to_the_second(
    monkeypatch: pytest.MonkeyPatch,
    reads: tuple[int | None, int | None],
    window: tuple[float, float] | None,
) -> None:
    """Attribution gets both ends of the window, and only when the count rose."""
    _stub_probes(monkeypatch)
    seen: list[tuple[float, float] | None] = []
    counts = iter(reads)
    clock = [100.0]

    def read_counter(_unit: dict[str, str]) -> int | None:
        """Return the next scripted count."""
        return next(counts)

    def sample(_seconds: float) -> str:
        """Let the sampling window take a minute."""
        clock[0] = 160.0
        return ""

    def observe(
        _unit: dict[str, str],
        moment: instance_api.Moment,
    ) -> instance_api.Instance:
        """Record the window the dashboard passes on."""
        seen.append(moment.rose_during)
        return _INSTANCE

    monkeypatch.setattr(dashboard_api.mold_api, "mold_sample", sample)
    counter = instance_api.Counter(clock=lambda: clock[0], oom_kills=read_counter)
    args = argparse.Namespace(sample=0.05, timeout=1.0, log_window=5.0)
    snapshots = dashboard_api.Snapshots({}, {"assessments": {}})
    dashboard_api.dashboard(args, snapshots, counter, observe)
    assert seen == [window], "the window brackets the dashboard's sample"


@pytest.mark.parametrize(
    ("counts", "rose"),
    [((1, 2), True), ((2, 2), False), ((None, 2), False), ((1, None), False)],
    ids=["rose", "unchanged", "no-first-read", "no-second-read"],
)
def test_the_observation_decides_whether_the_counter_rose(
    counts: tuple[int | None, int | None], *, rose: bool
) -> None:
    """The window is evidence only when both reads were made and it grew."""
    first, last = counts
    window = instance_api.rose_during(
        instance_api.CounterReading(100.0, first),
        instance_api.CounterReading(160.0, last),
    )
    assert window == ((100.0, 160.0) if rose else None), counts


@pytest.mark.parametrize(
    "case",
    [
        ({"ControlGroup": "/lody"}, "oom 3\noom_kill 2\n", 2),
        ({"ControlGroup": "/lody"}, "oom 3\n", None),
        ({}, "oom_kill 2\n", None),
    ],
    ids=["counted", "no-counter", "no-cgroup"],
)
def test_the_oom_counter_is_read_from_the_units_cgroup(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    case: tuple[dict[str, str], str, int | None],
) -> None:
    """The real reader, on a ``memory.events`` file."""
    unit, events, expected = case
    (tmp_path / "memory.events").write_text(events, encoding="utf-8")
    monkeypatch.setattr(
        instance_api.unit_api,
        "cgroup",
        lambda found: tmp_path if found.get("ControlGroup") else None,
    )
    assert instance_api.oom_kills(unit) == expected, unit
