"""Keep an unreadable process map apart from a map without WASM.

The Lody memory row falls back to the journal proxy in both cases, and names
the cause only when the map could not be read.
"""

from pathlib import Path

import pytest
from test_sysdoctor_lody_memory import _line, _probe
from test_sysdoctor_lody_runner import UNIT as RUNNER_UNIT
from test_sysdoctor_lody_runner import _forbid_journal, _log_line, _logs, _tree

import sysdoctor.lody as lody_api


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
    original = Path.read_text

    def refuse(
        path: Path, encoding: str | None = None, errors: str | None = None
    ) -> str:
        """Fail only the map read, the way procfs does."""
        if path.name == "maps":
            raise error
        return original(path, encoding=encoding, errors=errors)

    monkeypatch.setattr(Path, "read_text", refuse)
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


def test_a_supervised_worker_without_a_map_keeps_its_log_readings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The runner path names the failed read beside the log-file proxy."""
    proc = _tree(tmp_path)
    _logs(tmp_path, monkeypatch, _log_line(120, external=3000, buffers=500))
    _forbid_journal(monkeypatch)
    row = lody_api.lody_memory(RUNNER_UNIT, 3, proc)
    assert "; WASM map unavailable (not found); non-ArrayBuffer external " in row, (
        "a worker with no readable map still reports the cause"
    )
    assert "non-ArrayBuffer external 2500 MiB (peak 2500)" in row, (
        "the log reading still supplies the proxy"
    )
