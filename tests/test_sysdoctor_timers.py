"""Report the scratch-sweep and uv-cache-prune timers beside the Rust cleanup.

A sweep that silently fails, or only ever runs dry, lets the disk fill. Each
row says the last result and when it ran, or that the timer is not installed.
"""

import json
import re
import subprocess  # ruff: ignore[suspicious-subprocess-import] - only its result type; no process runs.

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

import sysdoctor.command as command_api
import sysdoctor.host as host_api
import sysdoctor.timer_journal as journal_api
import sysdoctor.timer_report as timers_api

STARTED = "Fri 2027-01-01 03:00:01 UTC"
# The second in which the last run started, and every journal line is stamped.
STARTED_AT = 1_798_772_401
# The invocation identifiers of the last run and of the one before it.
THIS_RUN = "0f" * 16
EARLIER_RUN = "e1" * 16
RAN = "Fri 2027-01-01 03:00:05 UTC"
STEMS = ("stale-scratch-sweep", "uv-cache-prune")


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
        "InvocationID": THIS_RUN,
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


def _record(message: str | tuple[str | None, str]) -> str:
    """Export one message with its run's identifier, the last run's unless said."""
    run, text = message if isinstance(message, tuple) else (THIS_RUN, message)
    fields = {"__REALTIME_TIMESTAMP": str(int((STARTED_AT + 0.3) * 1e6))}
    if run is not None:
        fields["_SYSTEMD_INVOCATION_ID"] = run
    return json.dumps(fields | {"MESSAGE": text})


class _Journal:
    """Answer as the shared journal reader would, and note the reads asked for."""

    def __init__(
        self, *messages: str | tuple[str | None, str], failed: bool = False
    ) -> None:
        """Script the sweep journal's records."""
        self.calls: list[list[str]] = []
        self.reply = None if failed else "\n".join(map(_record, messages))

    def __call__(self, argv: list[str], _timeout: float) -> str | None:
        """Record one read and return the script."""
        self.calls.append(argv)
        return self.reply


def _rows(
    units: dict[str, dict[str, str]], journal: _Journal | None = None
) -> dict[str, str]:
    """Render both timer rows from a scripted journal."""
    return dict(timers_api.timer_rows(units, 3, journal or _Journal()))


@pytest.mark.parametrize(
    ("stem", "label"),
    [(STEMS[0], "Scratch sweep"), (STEMS[1], "uv cache prune")],
)
def test_a_successful_run_is_healthy_and_dated(stem: str, label: str) -> None:
    """The row gives the last result and when the unit last ran."""
    journal = _Journal("removed 2 directories, about 100 bytes; kept 1")
    row = _rows(_units(stem), journal)[label]
    assert row.startswith("Healthy (oneshot idle); timer active/waiting; "), row
    assert f"last result=success, exit=0; finished {RAN}" in row, row
    assert "dry run" not in row, "a real run is not called dry"


@pytest.mark.parametrize("stem", STEMS)
def test_a_failed_run_is_a_warning(stem: str) -> None:
    """A failure shows its result and exit status, and claims no run mode."""
    journal = _Journal("would remove 1 directories, about 1 bytes; kept 0")
    failed = {"ActiveState": "failed", "Result": "exit-code", "ExecMainStatus": "1"}
    rows = _rows(_units(stem, failed), journal)
    row = next(row for row in rows.values() if row.startswith("WARNING"))
    assert "service failed; result=exit-code, exit=1" in row, row
    assert "dry run" not in row, "an earlier run's summary is not this run's"
    assert not journal.calls, "a failed run needs no journal read"


def test_absent_units_are_not_installed() -> None:
    """A host without the timers says so, and reads no journal."""
    journal = _Journal()
    units: dict[str, dict[str, str]] = {
        f"{stem}.{kind}": {"LoadState": "not-found", "ActiveState": "inactive"}
        for stem in STEMS
        for kind in ("service", "timer")
    }
    assert set(_rows(units, journal).values()) == {"Not installed"}, "explicit"
    assert not journal.calls, "there is nothing to read"


def test_the_user_manager_is_asked_for_the_units_the_rows_need(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real unit probe's reply reaches both rows."""
    journal = _Journal("removed 1 directories, about 1 bytes; kept 0")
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
    rows = _rows(host_api.services(3), journal)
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


def test_no_run_since_boot_is_not_called_healthy() -> None:
    """A restarted manager forgets the result, so none is claimed."""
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
    timer: dict[str, str], warning: str
) -> None:
    """A successful last run does not help if there will be no next one."""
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
    messages: tuple[str, ...] | None,
    note: str,
) -> None:
    """A dry run removes nothing, so it must not pass for a sweep."""
    journal = _Journal(*(messages or ()), failed=messages is None)
    row = _rows(_units("stale-scratch-sweep"), journal)["Scratch sweep"]
    assert row.endswith(note), row
    assert journal.calls == [command_api.SWEEP_JOURNAL], "one allowlisted read"


DRY = "would remove 3 directories, about 2147483648 bytes; kept 4"
REAL = "removed 5 directories, about 9 bytes; kept 0"
NO_SUMMARY = "; run mode unknown: no run summary in the journal"


DRY_NOTE = "; dry run: would remove 3 directories, 2.0 GiB"


@pytest.mark.parametrize(
    ("messages", "note"),
    [
        # The journal lost the last run's line and holds an earlier run's,
        # written in the same second as the last run started.
        pytest.param(((EARLIER_RUN, REAL),), NO_SUMMARY, id="earlier-real-line-only"),
        pytest.param(((EARLIER_RUN, DRY),), NO_SUMMARY, id="earlier-dry-line-only"),
        pytest.param(((None, DRY),), NO_SUMMARY, id="a-line-with-no-identifier"),
        pytest.param((DRY,), DRY_NOTE, id="the-last-runs-own-line"),
        pytest.param((DRY, (EARLIER_RUN, REAL)), DRY_NOTE, id="another-run-after-it"),
    ],
)
def test_only_the_last_runs_summary_tells_its_mode(
    messages: tuple[str | tuple[str | None, str], ...], note: str
) -> None:
    """A line from any other invocation says nothing about the last one."""
    row = _rows(_units("stale-scratch-sweep"), _Journal(*messages))["Scratch sweep"]
    assert row.endswith(note), row


def test_without_the_runs_identifier_the_mode_is_unknown() -> None:
    """No summary can be tied to a run that the manager does not identify."""
    journal = _Journal(REAL)
    units = _units("stale-scratch-sweep", {"InvocationID": ""})
    row = _rows(units, journal)["Scratch sweep"]
    assert row.endswith("; run mode unknown: run identity unreadable"), row
    assert not journal.calls, "there is nothing to match"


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


_DIGITS = st.sampled_from(["0", "7", "12", "123456789012", "٣", "\uff19", "²"])
_WORDS = st.sampled_from(["would remove", "removed", "would removed", "kept", ""])


@settings(deadline=None)
@given(word=_WORDS, count=_DIGITS, size=_DIGITS, tail=st.sampled_from(["bytes", "B"]))
def test_the_journal_filter_and_the_parser_read_the_same_summaries(
    word: str, count: str, size: str, tail: str
) -> None:
    """A line that the parser reads must be one that the journal read returns."""
    message = f"{word} {count} directories, about {size} {tail}"
    argv = command_api.SWEEP_JOURNAL
    pattern = argv[argv.index("--grep") + 1]
    if journal_api.SUMMARY.match(message):
        # journalctl matches [0-9] against ASCII digits only.
        assert re.match(pattern, message), message
    elif re.match(pattern, message):
        assert not (size.isascii() and tail == "bytes"), message
