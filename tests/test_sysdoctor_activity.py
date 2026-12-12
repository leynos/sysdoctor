"""Keep the dashboard's log scan available when a retained log is damaged."""

import datetime as dt
import typing as typ

import sysdoctor.activity as activity_api
import sysdoctor.command as command_api

if typ.TYPE_CHECKING:
    from pathlib import Path

    import pytest


def _damaged_archive(path: Path) -> None:
    """Write a gzip member with a valid header and an invalid deflate block."""
    path.write_bytes(
        b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\x03" + b"\xff" * 4 + b"\x00" * 8
    )


def test_damaged_archive_is_a_partial_scan_not_a_crash(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A corrupt archive cannot abort the dashboard's log activity row."""
    logs = tmp_path / ".lody/logs"
    logs.mkdir(parents=True)
    stamp = dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:23] + "Z"
    (logs / "2020-01-01.log").write_text(f"{stamp} sync failed\n", encoding="utf-8")
    _damaged_archive(logs / "2020-01-01.log.1.gz")
    monkeypatch.setenv("HOME", str(tmp_path))

    row = activity_api.log_activity(5)

    assert row.startswith("Partial scan; at least "), row
    assert "1 sync failures" in row, "the readable log still contributes its count"


def test_cleanup_activity_skips_non_object_records(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A JSON null cannot abort the cleanup row's later valid evidence."""
    import json

    event = {
        "operation": "sweep",
        "lifecycle": "finish",
        "outcome": "ok",
        "scanned": 4,
        "deleted": 2,
        "unidentified": 0,
        "dry_run": False,
    }
    output = "\n".join([
        "null",
        json.dumps({
            "MESSAGE": "rust-cleanup-event " + json.dumps(event),
            "__REALTIME_TIMESTAMP": "1700000000000000",
        }),
    ])
    monkeypatch.setattr(command_api, "command", lambda _argv, _timeout: (0, output))

    row = activity_api.cleanup_activity(3)

    assert row.startswith("last sweep "), row
    assert "deleted=2" in row, "the valid sweep must still be reported"
