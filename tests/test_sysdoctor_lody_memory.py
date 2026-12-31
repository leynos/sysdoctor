"""Exercise Lody memory readings from the sysdoctor diagnostic.

Synthetic process maps and journal records isolate its measurement and output.
"""

import json
import subprocess  # ruff: ignore[suspicious-subprocess-import] - tests exercise the fixed read-only process boundary.
import time
from pathlib import Path

import pytest

import sysdoctor.command as command_api
import sysdoctor.lody as lody_api

UNIT = {"ActiveState": "active", "MainPID": "4242"}
RESERVATION_MIB = 10240
# A readable map of UNIT's process that holds no WASM reservation.
NO_WASM_PROC = Path(__file__).parent / "data" / "lody_proc"


def _line(external: int, buffers: int, *, age: float = 120.0, lag: int = 22437) -> str:
    """Render one journal record using Lody's real ``[event-loop]`` format.

    Returns
    -------
    str
        A JSON journal record as ``journalctl -o json`` prints it.
    """
    message = (
        f"[event-loop] lody start timer lag detected: fired {lag}ms late "
        "(threshold=5000ms interval=1000ms elapsed=23437ms cpu=82228ms "
        "cpuRatio=3.51 rss=6291MiB heapUsed=868MiB heapLimit=4144MiB "
        f"heapUsedPct=20.9 external={external}MiB arrayBuffers={buffers}MiB)"
    )
    stamp = int((time.time() - age) * 1e6)
    return json.dumps({"MESSAGE": message, "__REALTIME_TIMESTAMP": str(stamp)})


def _maps(
    tmp_path: Path, *mib_sizes: int, reservation_mib: int = RESERVATION_MIB
) -> Path:
    """Write an address-space map holding WASM reservations of the given sizes.

    Returns
    -------
    Path
        A synthetic procfs root containing the daemon's map.
    """
    proc = tmp_path / "proc"
    (proc / UNIT["MainPID"]).mkdir(parents=True)
    lines = []
    start = 0x7F0000000000
    for size in mib_sizes:
        accessible = start + (size << 20)
        reserved = start + (reservation_mib << 20)
        lines += [
            f"{start:x}-{accessible:x} rw-p 00000000 00:00 0",
            f"{accessible:x}-{reserved:x} ---p 00000000 00:00 0",
        ]
        start = reserved + (1 << 20)
    (proc / UNIT["MainPID"] / "maps").write_text("\n".join(lines) + "\n")
    return proc


def _probe(
    monkeypatch: pytest.MonkeyPatch,
    result: tuple[int, str, bool],
    unit: dict[str, str] = UNIT,
    proc_root: Path = NO_WASM_PROC,
) -> tuple[str, list[list[str]]]:
    """Run the row against a scripted journal result, recording its commands.

    Returns
    -------
    tuple[str, list[list[str]]]
        The rendered Lody memory assessment and each journal command issued.
    """
    function = lody_api.lody_memory
    calls: list[list[str]] = []

    def probe(argv: list[str], _timeout: float) -> tuple[int, str, bool]:
        """Record the command and return the scripted journal result."""
        calls.append(argv)
        return result

    monkeypatch.setattr(command_api, "run_probe", probe)
    return function(unit, 3, proc_root), calls


def _memory(
    monkeypatch: pytest.MonkeyPatch, code: int, output: str, *, complained: bool = False
) -> str:
    """Render the row for the running daemon from scripted journal output.

    Returns
    -------
    str
        The rendered Lody memory assessment.
    """
    return _probe(monkeypatch, (code, output, complained))[0]


def test_latest_reading_and_peak_come_from_the_journal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Show the newest figures, keeping an earlier higher value as the peak."""
    output = "\n".join([_line(3000, 500, age=600), _line(2848, 848)])
    row = _memory(monkeypatch, 0, output)
    *figures, provenance = row.split("; ")
    assert figures == [
        "non-ArrayBuffer external 2000 MiB (peak 2500)",
        "RSS 6291 MiB",
        "V8 heap 868/4144 MiB",
        "external 2848 MiB, ArrayBuffers 848 MiB",
        "lag 22.4s",
    ], "the latest line's figures lead, with the run's peak beside them"
    assert provenance.startswith("latest of 2 readings at "), (
        "state how many readings were seen"
    )
    assert provenance.endswith("(2m ago)"), "show the age, since readings are irregular"


def test_latest_reading_ignores_journal_output_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Choose by timestamp, because journal output need not be printed in order."""
    output = "\n".join([_line(2848, 848), _line(1327, 11, age=600)])
    assert _memory(monkeypatch, 0, output).startswith(
        "non-ArrayBuffer external 2000 MiB (peak 2000); "
    ), "the newest timestamp is the latest reading, wherever it is printed"


@pytest.mark.parametrize(
    ("external", "warns"),
    [(4431, False), (4432, True), (5100, True)],
)
def test_warning_starts_at_the_threshold(
    monkeypatch: pytest.MonkeyPatch, external: int, *, warns: bool
) -> None:
    """Warn from 3584 MiB, well before the crashes seen at about 4.2 GiB."""
    row = _memory(monkeypatch, 0, _line(external, 848))
    assert row.startswith("WARNING: near the 4 GiB WASM limit") is warns, (
        "the warning follows non-ArrayBuffer external, not the raw external figure"
    )


def test_warning_persists_after_a_lower_latest_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Base the warning on the peak, because WASM memory cannot shrink."""
    output = "\n".join([_line(4500, 800, age=600), _line(3000, 800)])
    assert _memory(monkeypatch, 0, output).startswith("WARNING: "), (
        "a dip in the proxy figure does not mean that WASM memory was released"
    )


def test_probe_is_scoped_to_the_running_daemon(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exclude readings from before a restart by matching the main PID."""
    _row, calls = _probe(monkeypatch, (1, "", False))
    assert "_PID=4242" in calls[0], "only the current process's readings count"
    assert "_SYSTEMD_USER_UNIT=lody-daemon.service" in calls[0], (
        "a reused PID in another unit must not match"
    )
    grep = calls[0].index("--grep")
    assert calls[0][grep + 1] == r"\[event-loop\]", (
        "filter in journalctl so other output cannot push readings past the limit"
    )


def test_successful_probe_without_readings_reports_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A quiet daemon is identified from successful output, not an exit status."""
    assert _memory(monkeypatch, 0, "").startswith(
        "No [event-loop] reading from this daemon yet"
    ), "a fresh daemon with no lag has nothing to report yet"


def test_silent_empty_match_reports_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Treat journalctl's silent exit 1 as a ``--grep`` that matched nothing."""
    assert _memory(monkeypatch, 1, "").startswith(
        "No [event-loop] reading from this daemon yet"
    ), "an empty match is a quiet daemon, not a failed probe"


@pytest.mark.parametrize(
    ("code", "output", "complained"),
    [
        (-1, "", False),
        (1, "", True),
        (1, "{}", False),
        (2, "", False),
        (2, "", True),
    ],
)
def test_probe_failures_are_explicit(
    monkeypatch: pytest.MonkeyPatch, code: int, output: str, *, complained: bool
) -> None:
    """Separate a failed or timed-out probe from an absence of readings."""
    assert _memory(monkeypatch, code, output, complained=complained) == (
        "Unavailable: Lody journal probe failed"
    ), "a failed probe must not look like a quiet daemon"


@pytest.mark.parametrize(
    "case",
    [
        (0, "out", "", (0, "out", False)),
        (1, "", "bad", (1, "", True)),
        (1, "", "", (1, "", False)),
    ],
    ids=["quiet", "complained", "failed-silently"],
)
def test_run_probe_reports_stderr_without_its_text(
    monkeypatch: pytest.MonkeyPatch,
    case: tuple[int, str, str, tuple[int, str, bool]],
) -> None:
    """Flag whether a probe complained, without carrying the complaint."""
    returncode, stdout, stderr, expected = case
    result = subprocess.CompletedProcess([], returncode, stdout=stdout, stderr=stderr)
    monkeypatch.setattr(command_api.subprocess, "run", lambda *_args, **_kwargs: result)

    probe = command_api.run_probe(
        command_api.companion_command("sysdoctor.cargo_cache"), 10
    )

    assert probe == expected, "only the presence of stderr output is reported"


@pytest.mark.parametrize(
    "unit",
    [
        {},
        {"ActiveState": "failed", "MainPID": "0"},
        {"ActiveState": "active", "MainPID": "0"},
        {"ActiveState": "active"},
    ],
)
def test_a_stopped_daemon_is_not_probed(
    monkeypatch: pytest.MonkeyPatch, unit: dict[str, str]
) -> None:
    """Avoid an unscoped journal query when there is no process to match."""
    row, calls = _probe(monkeypatch, (0, "", False), unit)
    assert row == "Unavailable: Lody is not running", (
        "a stopped daemon has no current reading"
    )
    assert not calls, "the journal must not be queried without a main PID"


def test_malformed_and_unrelated_records_are_ignored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Skip records that are not usable, and never echo their text."""
    secret = json.dumps({
        "MESSAGE": "[event-loop] secret-value",
        "__REALTIME_TIMESTAMP": "1",
    })
    no_time = json.dumps({"MESSAGE": json.loads(_line(100, 10))["MESSAGE"]})
    binary = json.dumps({"MESSAGE": [1, 2], "__REALTIME_TIMESTAMP": "1"})
    output = "\n".join(["not json", "[]", secret, no_time, binary])
    row = _memory(monkeypatch, 0, output)
    assert row.startswith("No [event-loop] reading"), "nothing here is a reading"
    assert "secret-value" not in row, "journal text must not reach the dashboard"


def test_measured_wasm_size_leads_the_row(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Show each memory's real size ahead of the older log reading."""
    row, _calls = _probe(
        monkeypatch,
        (0, _line(2848, 848), False),
        proc_root=_maps(tmp_path, 119, 3711),
    )
    assert row.split("; ")[:2] == [
        "WARNING: near the 4 GiB WASM limit (warns at 3584 MiB)",
        "WASM heap 3711/4096 MiB (91%), other WASM 119 MiB",
    ], "the largest memory is compared with the 32-bit limit"


@pytest.mark.parametrize(
    ("size", "warns"),
    [(3583, False), (3584, True)],
)
def test_measured_size_replaces_the_proxy_for_warnings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, size: int, *, warns: bool
) -> None:
    """Warn on the measurement, since the proxy reads higher than the heap."""
    row, _calls = _probe(
        monkeypatch, (0, _line(5000, 0), False), proc_root=_maps(tmp_path, size)
    )
    assert row.startswith("WARNING: ") is warns, (
        "a high proxy reading must not override the measured size"
    )


@pytest.mark.parametrize(
    ("result", "suffix"),
    [
        ((1, "", True), "Unavailable: Lody journal probe failed"),
        (
            (1, "", False),
            (
                "No [event-loop] reading from this daemon yet; "
                "Lody logs them only when its event loop lags"
            ),
        ),
    ],
)
def test_measurement_survives_a_missing_log_reading(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    result: tuple[int, str, bool],
    suffix: str,
) -> None:
    """Keep the live measurement when the journal has nothing to add."""
    row, _calls = _probe(monkeypatch, result, proc_root=_maps(tmp_path, 1316))
    assert row == f"WASM heap 1316/4096 MiB (32%); {suffix}", (
        "the map does not depend on the journal"
    )


def test_split_map_ranges_count_as_one_memory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Join adjacent ranges, which the kernel can list separately after growth."""
    proc = tmp_path / "proc"
    (proc / UNIT["MainPID"]).mkdir(parents=True)
    start = 0x7F0000000000
    middle = start + (100 << 20)
    accessible = start + (300 << 20)
    reserved = start + (RESERVATION_MIB << 20)
    (proc / UNIT["MainPID"] / "maps").write_text(
        f"{start:x}-{middle:x} rw-p 00000000 00:00 0\n"
        f"{middle:x}-{accessible:x} rw-p 00000000 00:00 0\n"
        f"{accessible:x}-{reserved:x} ---p 00000000 00:00 0\n"
    )
    row, _calls = _probe(monkeypatch, (0, "", False), proc_root=proc)
    assert row.split("; ")[0] == "WASM heap 300/4096 MiB (7%)", (
        "one memory must not be reported as a smaller fragment"
    )


def test_other_mappings_are_not_mistaken_for_wasm(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Fall back to the proxy for maps without a matching reservation."""
    proc = tmp_path / "proc"
    (proc / UNIT["MainPID"]).mkdir(parents=True)
    (proc / UNIT["MainPID"] / "maps").write_text(
        "not a map line\n"
        "zz-yy rw-p 00000000 00:00 0\n"
        "1000000-5000000 rw-p 00000000 00:00 0 [heap]\n"
        "5000000-6000000 ---p 00000000 00:00 0\n"
    )
    row, _calls = _probe(monkeypatch, (0, _line(2848, 848), False), proc_root=proc)
    assert row.startswith("non-ArrayBuffer external 2000 MiB"), (
        "ordinary heaps and arenas must not look like WASM memory"
    )


@pytest.mark.parametrize("reservation_mib", [8192, 10240])
def test_supported_wasm_guard_spans_keep_the_live_measurement(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reservation_mib: int
) -> None:
    """Recognize isolated guards and guards merged with the next reservation."""
    proc = _maps(tmp_path, 3711, reservation_mib=reservation_mib)
    row, _calls = _probe(monkeypatch, (0, "", False), proc_root=proc)
    assert row.startswith(
        "WARNING: near the 4 GiB WASM limit (warns at 3584 MiB); "
        "WASM heap 3711/4096 MiB (91%)"
    ), "Both observed layouts retain the live measurement and its warning"


def test_non_utf8_map_pathnames_preserve_the_measurement(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A mapped filename with arbitrary bytes cannot abort the dashboard."""
    proc = _maps(tmp_path, 1316)
    path = proc / UNIT["MainPID"] / "maps"
    path.write_bytes(
        path.read_bytes() + b"800000000000-800000001000 r--p 0 00:00 0 /tmp/\xff\n"
    )
    row, _calls = _probe(monkeypatch, (0, "", False), proc_root=proc)
    assert row.startswith("WASM heap 1316/4096 MiB"), "Only numeric map fields matter"
