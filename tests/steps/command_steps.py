"""Share the steps that run the installed ``sysdoctor`` command.

A feature's test module loads them with
``pytest_plugins = ["steps.command_steps"]``.

A scenario describes a host by the commands it offers. Each is a stub in a
directory that is the command's whole ``PATH``, so nothing probes the real
service managers or journals.
"""

import os
import subprocess  # ruff: ignore[suspicious-subprocess-import] - runs the installed console script against stubs.
import sys
from pathlib import Path

import pytest
from pytest_bdd import given, parsers, then, when

# Above the kernel's largest process identifier, so it has no map to read.
ABSENT_PID = "4999999"


def add_command(host: Path, name: str, script: str) -> None:
    """Offer one command on the controlled host.

    Parameters
    ----------
    host : Path
        The directory serving as the host's ``PATH``.
    name : str
        The command's name.
    script : str
        The body of the POSIX shell script that answers it.

    Examples
    --------
    ``add_command(host, "journalctl", "exit 1")`` stubs an empty journal.
    """
    command = host / name
    command.write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8")
    command.chmod(0o755)


@pytest.fixture
def host(tmp_path: Path) -> Path:
    """Provide a host with empty journals and no other commands.

    Returns
    -------
    Path
        The directory holding the host's commands.
    """
    directory = tmp_path / "host"
    directory.mkdir()
    for name in ("journalctl", "sudo"):
        add_command(directory, name, "exit 1")
    return directory


@given("a host whose Lody unit runs a process with no readable map")
def lody_without_a_map(host: Path) -> None:
    """Report an active Lody unit whose main process does not exist."""
    unit = (
        "Id=lody-daemon.service\\nLoadState=loaded\\nActiveState=active\\n"
        f"MainPID={ABSENT_PID}\\n"
    )
    add_command(host, "systemctl", f"printf '{unit}'")


@when("the installed sysdoctor command runs", target_fixture="completed")
def run_command(host: Path, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    """Run the console script with the stubs as its only commands.

    Returns
    -------
    subprocess.CompletedProcess[str]
        The finished process with its captured output.
    """
    environment = os.environ | {"PATH": str(host), "HOME": str(tmp_path)}
    environment["XDG_CACHE_HOME"] = str(tmp_path / "cache")
    script = Path(sys.executable).parent / "sysdoctor"
    return subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] - argv is a fixed list.
        [str(script), "--sample", "0.05", "--width", "400"],
        env=environment,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )


@then(parsers.parse("the command exits with status {status:d}"))
def exits_with(completed: subprocess.CompletedProcess[str], status: int) -> None:
    """Check the exit status, showing any error output."""
    assert completed.returncode == status, completed.stderr


@then(parsers.parse('the "{area}" row contains "{text}"'))
def row_contains(
    completed: subprocess.CompletedProcess[str], area: str, text: str
) -> None:
    """Check one printed row of the table."""
    lines = (line.strip() for line in completed.stdout.splitlines())
    rows = [line for line in lines if line.startswith(f"{area}  ")]
    assert len(rows) == 1, completed.stdout
    assert text in rows[0], rows[0]
