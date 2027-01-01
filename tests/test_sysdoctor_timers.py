"""Report the scratch-sweep and uv-cache-prune timers beside the Rust cleanup.

A sweep that silently fails, or only ever runs dry, lets the disk fill. Each
row says the last result and when it ran, or that the timer is not installed.
"""

import datetime as dt
import json
import subprocess  # ruff: ignore[suspicious-subprocess-import] - only its result type; no process runs.
import time
import typing as typ

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

import sysdoctor.command as command_api
import sysdoctor.host as host_api
import sysdoctor.timers as timers_api

if typ.TYPE_CHECKING:
    import collections.abc as cabc

STARTED = "Fri 2027-01-01 03:00:01 UTC"
STARTED_AT = dt.datetime(2027, 1, 1, 3, 0, 1, tzinfo=dt.UTC).timestamp()
RAN = "Fri 2027-01-01 03:00:05 UTC"
STEMS = ("stale-scratch-sweep", "uv-cache-prune")


@pytest.fixture
def utc(monkeypatch: pytest.MonkeyPatch) -> cabc.Iterator[None]:
    """Run in the zone that the fixture's unit timestamps name."""
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


pytestmark = pytest.mark.usefixtures(utc.__name__)


def _units(
    stem: str,
    service: dict[str, str] | None = None,
    timer: dict[str, str] | None = None,
) -> dict[str, dict[str, str]]:
    """Describe an installed, idle timer whose last run succeeded."""
    healthy_service = {
        "LoadState": "loaded",
        "ActiveState": "inactive",
        "Result": "success",
        "ExecMainStatus": "0",
        "ExecMainStartTimestamp": STARTED,
        "ExecMainExitTimestamp": RAN,
    }
    healthy_timer = {
        "LoadState": "loaded",
        "ActiveState": "active",
        "SubState": "waiting",
        "UnitFileState": "enabled",
        "LastTriggerUSec": "Fri 2027-01-01 03:00:00 UTC",
    }
    return {
        f"{stem}.service": healthy_service | (service or {}),
        f"{stem}.timer": healthy_timer | (timer or {}),
    }


def _record(message: str | tuple[float, str]) -> str:
    """Export one message, stamped seconds after the last run's start."""
    after, text = message if isinstance(message, tuple) else (2.0, message)
    stamp = str(int((STARTED_AT + after) * 1e6))
    return json.dumps({"__REALTIME_TIMESTAMP": stamp, "MESSAGE": text})


def _journal(
    monkeypatch: pytest.MonkeyPatch,
    *messages: str | tuple[float, str],
    failed: bool = False,
) -> list[list[str]]:
    """Script the sweep journal's records and note which reads were asked for."""
    calls: list[list[str]] = []
    records = "\n".join(_record(message) for message in messages)

    def read(argv: list[str], _timeout: float) -> str | None:
        """Answer as the shared journal reader would."""
        calls.append(argv)
        return None if failed else records

    monkeypatch.setattr(timers_api.activity_api, "journal_output", read)
    return calls


def _rows(units: dict[str, dict[str, str]]) -> dict[str, str]:
    """Render both timer rows."""
    return dict(timers_api.timer_rows(units, 3))


@pytest.mark.parametrize(
    ("stem", "label"),
    [(STEMS[0], "Scratch sweep"), (STEMS[1], "uv cache prune")],
)
def test_a_successful_run_is_healthy_and_dated(
    monkeypatch: pytest.MonkeyPatch, stem: str, label: str
) -> None:
    """The row gives the last result and when the unit last ran."""
    _journal(monkeypatch, "removed 2 directories, about 100 bytes; kept 1")
    row = _rows(_units(stem))[label]
    assert row.startswith("Healthy (oneshot idle); timer active/waiting; "), row
    assert f"last result=success, exit=0; finished {RAN}" in row, row
    assert "dry run" not in row, "a real run is not called dry"


@pytest.mark.parametrize("stem", STEMS)
def test_a_failed_run_is_a_warning(monkeypatch: pytest.MonkeyPatch, stem: str) -> None:
    """A failure shows its result and exit status, and claims no run mode."""
    calls = _journal(monkeypatch, "would remove 1 directories, about 1 bytes; kept 0")
    failed = {"ActiveState": "failed", "Result": "exit-code", "ExecMainStatus": "1"}
    rows = _rows(_units(stem, failed))
    row = next(row for row in rows.values() if row.startswith("WARNING"))
    assert "service failed; result=exit-code, exit=1" in row, row
    assert "dry run" not in row, "an earlier run's summary is not this run's"
    assert not calls, "a failed run needs no journal read"


def test_absent_units_are_not_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    """A host without the timers says so, and reads no journal."""
    calls = _journal(monkeypatch)
    units: dict[str, dict[str, str]] = {
        f"{stem}.{kind}": {"LoadState": "not-found", "ActiveState": "inactive"}
        for stem in STEMS
        for kind in ("service", "timer")
    }
    assert set(_rows(units).values()) == {"Not installed"}, "absence is explicit"
    assert not calls, "there is nothing to read"


def test_the_user_manager_is_asked_for_the_units_the_rows_need(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real unit probe's reply reaches both rows."""
    _journal(monkeypatch, "removed 1 directories, about 1 bytes; kept 0")
    installed = _units(STEMS[0]) | _units(STEMS[1])

    def manager(
        argv: list[str], **_options: object
    ) -> subprocess.CompletedProcess[str]:
        """Answer the owner's ``systemctl show`` for each requested unit."""
        is_owners = argv[:3] == ["systemctl", "--user", "show"]
        blocks = []
        for name in argv:
            if is_owners and name in installed:
                lines = [f"{key}={value}" for key, value in installed[name].items()]
                blocks.append("\n".join([f"Id={name}", *lines]))
        return subprocess.CompletedProcess(argv, 0, "\n\n".join(blocks), "")

    # Stub the process, not the probe, so the allowlist judges the whole vector.
    monkeypatch.setattr(command_api.subprocess, "run", manager)
    rows = _rows(host_api.services(3))
    assert all(row.startswith("Healthy (oneshot idle); ") for row in rows.values()), (
        f"both service and timer pairs must be requested: {rows}"
    )


def test_a_failed_manager_probe_is_not_called_absent() -> None:
    """Without an answer, installation is unknown."""
    assert set(_rows({}).values()) == {
        "Unavailable: the user manager could not be queried"
    }, "a failed probe is not an absent unit"


def test_half_an_installation_is_a_warning() -> None:
    """A service without its timer never runs by itself."""
    units = _units("uv-cache-prune", timer={"LoadState": "not-found"})
    assert _rows(units)["uv cache prune"] == "WARNING: timer unit not-found", (
        "name the missing half"
    )


def test_no_run_since_boot_is_not_called_healthy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A restarted manager forgets the result, so none is claimed."""
    _journal(monkeypatch)
    units = _units("uv-cache-prune", {"ExecMainExitTimestamp": ""})
    row = _rows(units)["uv cache prune"]
    assert row.startswith("No run since the user manager started; "), row
    assert "last timer trigger Fri 2027-01-01 03:00:00 UTC" in row, row
    assert "no recorded result" in row, row
    assert "result=success" not in row, "a default result is not a run's result"
    assert "exit=0" not in row, "nor is a default exit status"


@pytest.mark.parametrize(
    ("timer", "warning"),
    [
        pytest.param(
            {"ActiveState": "inactive"}, "WARNING: timer inactive;", id="inactive"
        ),
        pytest.param(
            {"UnitFileState": "disabled"},
            "WARNING: timer autostart disabled;",
            id="disabled",
        ),
    ],
)
def test_a_loaded_timer_that_will_not_fire_is_a_warning(
    monkeypatch: pytest.MonkeyPatch, timer: dict[str, str], warning: str
) -> None:
    """A successful last run does not help if there will be no next one."""
    _journal(monkeypatch, "removed 1 directories, about 1 bytes; kept 0")
    row = _rows(_units("uv-cache-prune", timer=timer))["uv cache prune"]
    assert row.startswith(warning), row


@pytest.mark.parametrize(
    ("messages", "note"),
    [
        pytest.param(
            (
                "removed 5 directories, about 9 bytes; kept 0",
                "would remove 3 directories, about 2147483648 bytes; kept 4",
            ),
            "; dry run: would remove 3 directories, 2.0 GiB",
            id="newest-run-was-dry",
        ),
        pytest.param(
            (), "; run mode unknown: no run summary in the journal", id="rotated"
        ),
        pytest.param(None, "; run mode unknown: journal unavailable", id="unreadable"),
    ],
)
def test_the_sweep_row_says_when_the_last_run_was_dry(
    monkeypatch: pytest.MonkeyPatch,
    messages: tuple[str, ...] | None,
    note: str,
) -> None:
    """A dry run removes nothing, so it must not pass for a sweep."""
    calls = _journal(monkeypatch, *(messages or ()), failed=messages is None)
    row = _rows(_units("stale-scratch-sweep"))["Scratch sweep"]
    assert row.endswith(note), row
    assert calls == [command_api.SWEEP_JOURNAL], "one allowlisted read"


DRY = "would remove 3 directories, about 2147483648 bytes; kept 4"
REAL = "removed 5 directories, about 9 bytes; kept 0"
NO_SUMMARY = "; run mode unknown: no run summary in the journal"


@pytest.mark.parametrize(
    ("message", "note"),
    [
        # The journal lost the last run's line and holds an earlier run's.
        pytest.param((-86400.0, REAL), NO_SUMMARY, id="old-real-line-only"),
        pytest.param((-86400.0, DRY), NO_SUMMARY, id="old-dry-line-only"),
        pytest.param(
            (0.3, DRY),
            "; dry run: would remove 3 directories, 2.0 GiB",
            id="in-the-same-second-as-the-start",
        ),
    ],
)
def test_only_the_last_runs_summary_tells_its_mode(
    monkeypatch: pytest.MonkeyPatch, message: tuple[float, str], note: str
) -> None:
    """An earlier run's line says nothing about the last one."""
    _journal(monkeypatch, message)
    row = _rows(_units("stale-scratch-sweep"))["Scratch sweep"]
    assert row.endswith(note), row
    assert note or "dry run" not in row, row


@pytest.mark.parametrize("started", ["", "n/a", "Fri 2027-01-01 UTC"])
def test_without_the_runs_start_the_mode_is_unknown(
    monkeypatch: pytest.MonkeyPatch, started: str
) -> None:
    """No summary can be tied to a run whose start cannot be read."""
    _journal(monkeypatch, REAL)
    units = _units("stale-scratch-sweep", {"ExecMainStartTimestamp": started})
    row = _rows(units)["Scratch sweep"]
    assert row.endswith("; run mode unknown: run start unreadable"), row


# No deadline: pure rendering, and a loaded runner can stall any example.
@settings(deadline=None)
@given(
    result=st.text(max_size=12).filter(lambda value: value != "success"),
    state=st.sampled_from(["inactive", "failed"]),
    stem=st.sampled_from(STEMS),
)
def test_an_unsuccessful_result_is_never_healthy(
    result: str, state: str, stem: str
) -> None:
    """Whatever the manager calls the failure, the row warns."""
    rows = _rows(_units(stem, {"Result": result, "ActiveState": state}))
    label = "Scratch sweep" if stem == STEMS[0] else "uv cache prune"
    assert rows[label].startswith("WARNING: "), rows[label]
