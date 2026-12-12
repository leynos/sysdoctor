"""Verify the console entry points resolve and behave like the old launchers."""

import importlib
import os
import subprocess  # ruff: ignore[suspicious-subprocess-import] - tests run the installed console scripts.
import sys
import tomllib
import typing as typ
from pathlib import Path

import pytest

import sysdoctor.cli as cli_api
import sysdoctor.dashboard as dashboard_api

if typ.TYPE_CHECKING:
    import collections.abc as cabc

PROJECT = Path(__file__).resolve().parents[1]
COMMANDS = ("sysdoctor", "sysdoctor-buildlimits", "sysdoctor-cargo-cache")


def _declared_scripts() -> dict[str, str]:
    """Read the console scripts declared in ``pyproject.toml``."""
    document = tomllib.loads((PROJECT / "pyproject.toml").read_text(encoding="utf-8"))
    return document["project"]["scripts"]


def test_declared_console_scripts_name_the_three_commands() -> None:
    """Publish exactly the dashboard and its two companion samplers."""
    assert sorted(_declared_scripts()) == sorted(COMMANDS), (
        "the package must expose the three documented commands"
    )


@pytest.mark.parametrize("command", COMMANDS)
def test_every_console_script_target_is_callable(command: str) -> None:
    """Each declared target must import and name a callable."""
    module_name, _, attribute = _declared_scripts()[command].partition(":")
    target = getattr(importlib.import_module(module_name), attribute)

    assert callable(target), f"{command} must name a callable entry point"


def test_interrupt_maps_to_the_conventional_exit_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ctrl-C under ``watch`` ends quietly with the shell's SIGINT status."""

    def interrupted() -> int:
        """Simulate an operator interrupt during a dashboard refresh."""
        raise KeyboardInterrupt

    monkeypatch.setattr(dashboard_api, "main", interrupted)

    assert cli_api.main() == 130, "an interrupt must exit with status 130"


def test_dashboard_status_passes_through_the_entry_point(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Return the dashboard's own status when it is not interrupted."""
    monkeypatch.setattr(dashboard_api, "main", lambda: 7)

    assert cli_api.main() == 7, "the dashboard's exit status must be preserved"


def _scripts_directory() -> Path:
    """Locate the console scripts installed beside the running interpreter."""
    return Path(sys.executable).parent


@pytest.mark.parametrize("command", COMMANDS)
def test_every_installed_command_reports_help_from_an_unrelated_directory(
    command: str, tmp_path: Path
) -> None:
    """An installed command must import its modules without the source tree."""
    environment: cabc.Mapping[str, str] = {
        key: value
        for key, value in os.environ.items()
        if key not in {"PYTHONPATH", "PYTHONHOME"}
    }
    completed = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] - fixed argv list.
        [str(_scripts_directory() / command), "--help"],
        cwd=tmp_path,
        env=dict(environment),
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )

    assert completed.returncode == 0, (command, completed.stderr)
    assert "usage:" in completed.stdout, (command, completed.stdout)
