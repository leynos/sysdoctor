"""Keep an unreadable process map apart from a map without WASM.

The Lody memory row falls back to the journal proxy in both cases, and names
the cause only when the map could not be read.
"""

import functools
import json
import sys
from pathlib import Path

import pytest
from native_processes import add_process
from test_sysdoctor_lody_memory import _line, _probe
from test_sysdoctor_lody_runner import UNIT as RUNNER_UNIT
from test_sysdoctor_lody_runner import _forbid_journal, _log_line, _logs, _tree

import sysdoctor.agents as agents_api
import sysdoctor.command as command_api
import sysdoctor.dashboard as dashboard_api
import sysdoctor.host as host_api
import sysdoctor.lody as lody_api
import sysdoctor.lody_instance as instance_api
import sysdoctor.mold as mold_api
import sysdoctor.procfs as procfs_api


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


def _write_marked_procfs(proc: Path) -> None:
    """Give a fixture ``/proc`` a load and a Codex worker no real host has."""
    add_process(proc, 4242, "codex")
    (proc / "loadavg").write_text("9.87 6.54 3.21 1/1 4242\n", encoding="utf-8")


def _read_from(monkeypatch: pytest.MonkeyPatch, proc: Path) -> None:
    """Send every ``/proc`` read that ``dashboard.main`` makes to a fixture."""
    read = procfs_api.read

    def redirected(path: Path) -> str:
        """Read the fixture's copy of a ``/proc`` file."""
        if path.is_relative_to("/proc"):
            path = proc / path.relative_to("/proc")
        return read(path)

    monkeypatch.setattr(procfs_api, "read", redirected)
    # Their ``proc_root`` defaults are bound already, so pass the fixture in.
    for module, name in (
        (agents_api, "agent_inventory"),
        (lody_api, "lody_memory"),
        (mold_api, "mold_sample"),
    ):
        bound = functools.partial(getattr(module, name), proc_root=proc)
        monkeypatch.setattr(module, name, bound)


def _run_dashboard(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *flags: str,
) -> None:
    """Run ``main`` over a Lody unit whose process has no map."""
    proc = tmp_path / "proc"
    _write_marked_procfs(proc)
    _read_from(monkeypatch, proc)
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
        sys, "argv", ["sysdoctor", "--sample", "0.05", "--width", "400", *flags]
    )
    # The instance observation has its own ports, which default to this host.
    sources = instance_api.Sources(
        instance_api.Processes(proc),
        instance_api.Logs(tmp_path / ".lody" / "logs"),
        lambda _argv, _timeout: "",
        instance_api.Counter(oom_kills=lambda _unit: None),
    )
    assert dashboard_api.main(sources) == 0, "an unreadable map is not a failed run"


def test_the_printed_dashboard_names_an_unreadable_map(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The reason reaches the table that an operator reads."""
    _run_dashboard(monkeypatch, tmp_path)
    printed = capsys.readouterr().out
    rows = {line.split("  ")[0].strip(): line for line in printed.splitlines()}
    assert "load 9.87/6.54/3.21 " in rows["CPU"], "counters come from the fixture"
    assert "0 idle, 0 ended early, 1 unknown; sub-agents" in rows["Codex agents"], (
        "the only Codex worker is the fixture's"
    )
    assert "WASM map unavailable (not found); " in rows["Lody memory"], printed
    assert "Lody instance" in rows, "the instance row shares the table"


def test_the_json_document_carries_the_map_reason_and_the_instance(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """One document holds both rows and the instance's own object."""
    _run_dashboard(monkeypatch, tmp_path, "--json")
    document = json.loads(capsys.readouterr().out)
    assessments = document["assessments"]
    assert "WASM map unavailable (not found); " in assessments["Lody memory"], (
        "the reason reaches the document"
    )
    assert "Lody instance" in assessments, sorted(assessments)
    assert document["lody"]["worker"]["restarts"] is None, "no log was written"
