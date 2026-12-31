"""Keep an unreadable process map apart from a map without WASM.

The Lody memory row falls back to the journal proxy in both cases, and names
the cause only when the map could not be read.
"""

import sys
from pathlib import Path

import pytest
from test_sysdoctor_lody_memory import _line, _probe
from test_sysdoctor_lody_runner import UNIT as RUNNER_UNIT
from test_sysdoctor_lody_runner import _forbid_journal, _log_line, _logs, _tree

import sysdoctor.command as command_api
import sysdoctor.dashboard as dashboard_api
import sysdoctor.host as host_api
import sysdoctor.lody as lody_api


def _refuse_maps(monkeypatch: pytest.MonkeyPatch, error: type[OSError]) -> None:
    """Fail only the map read, the way procfs does."""
    original = Path.read_text

    def refuse(
        path: Path, encoding: str | None = None, errors: str | None = None
    ) -> str:
        """Raise for a process map and read everything else."""
        if path.name == "maps":
            raise error
        return original(path, encoding=encoding, errors=errors)

    monkeypatch.setattr(Path, "read_text", refuse)


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (FileNotFoundError, "not found"),
        (ProcessLookupError, "not found"),
        (PermissionError, "permission denied"),
        (OSError, "read failed"),
    ],
)
def test_an_unreadable_map_is_named_beside_the_proxy(
    monkeypatch: pytest.MonkeyPatch, error: type[OSError], reason: str
) -> None:
    """A failed probe must not pass for a map that shows no reservation."""
    _refuse_maps(monkeypatch, error)
    row, _calls = _probe(monkeypatch, (0, _line(4500, 800), False))
    assert row.startswith(
        "WARNING: near the 4 GiB WASM limit (warns at 3584 MiB); "
        f"WASM map unavailable ({reason}); "
        "non-ArrayBuffer external 3700 MiB (peak 3700)"
    ), "the row must give the cause and keep the journal proxy and its warning"
    assert "WASM heap" not in row, "a failed read must not report a measured size"


@pytest.mark.parametrize(
    ("result", "suffix"),
    [
        ((1, "", True), "Unavailable: Lody journal probe failed"),
        ((1, "", False), "No [event-loop] reading from this daemon yet; "),
    ],
)
def test_an_unreadable_map_is_named_without_a_reading(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    result: tuple[int, str, bool],
    suffix: str,
) -> None:
    """The map failure shows even when the journal gives nothing either."""
    row, _calls = _probe(monkeypatch, result, proc_root=tmp_path)
    assert row.startswith(f"WASM map unavailable (not found); {suffix}"), (
        "both observations must be reported separately"
    )


def test_a_readable_map_without_wasm_is_not_reported_as_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A successful read that finds no reservation is an ordinary fallback."""
    row, _calls = _probe(monkeypatch, (0, _line(2848, 848), False))
    assert row.startswith("non-ArrayBuffer external 2000 MiB"), (
        "the labelled proxy stands in without claiming a failure"
    )


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (FileNotFoundError, "not found"),
        (PermissionError, "permission denied"),
        (OSError, "read failed"),
    ],
)
def test_a_supervised_worker_without_a_map_keeps_its_log_readings(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    error: type[OSError],
    reason: str,
) -> None:
    """The runner path names the failed read beside the log-file proxy."""
    proc = _tree(tmp_path)
    _logs(tmp_path, monkeypatch, _log_line(120, external=3000, buffers=500))
    _forbid_journal(monkeypatch)
    _refuse_maps(monkeypatch, error)
    row = lody_api.lody_memory(RUNNER_UNIT, 3, proc)
    assert f"; WASM map unavailable ({reason}); non-ArrayBuffer external " in row, (
        "a worker with no readable map still reports the cause"
    )
    assert "non-ArrayBuffer external 2500 MiB (peak 2500)" in row, (
        "the log reading still supplies the proxy"
    )


def test_the_printed_dashboard_names_an_unreadable_map(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The reason reaches the table that an operator reads."""
    # Above the kernel's largest process identifier, so no map can exist.
    unit = {"ActiveState": "active", "MainPID": "4999999"}
    monkeypatch.setattr(
        host_api, "services", lambda _timeout: {command_api.UNITS[0]: unit}
    )
    monkeypatch.setattr(command_api, "command", lambda _argv, _timeout: (1, ""))
    monkeypatch.setattr(
        command_api, "run_probe", lambda _argv, _timeout: (1, "", False)
    )
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(
        sys, "argv", ["sysdoctor", "--sample", "0.05", "--width", "400"]
    )
    assert dashboard_api.main() == 0, "an unreadable map is not a failed run"
    printed = capsys.readouterr().out
    row = next(line for line in printed.splitlines() if "Lody memory" in line)
    assert "WASM map unavailable (not found); " in row, row
