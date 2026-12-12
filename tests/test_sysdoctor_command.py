"""Keep sysdoctor's probe boundary on its fixed read-only allowlist."""

import subprocess  # ruff: ignore[suspicious-subprocess-import] - tests exercise the fixed read-only process boundary.
import sys

import pytest

import sysdoctor.command as command_api

BUILDLIMITS_MODULE = "sysdoctor.buildlimits_cli"
CARGO_MODULE = "sysdoctor.cargo_cache"


def _allow(
    monkeypatch: pytest.MonkeyPatch,
    *,
    code: int = 0,
) -> list[tuple[list[str], dict[str, object]]]:
    """Stand in for the probe process and record each invocation.

    Returns
    -------
    list[tuple[list[str], dict[str, object]]]
        The argv and keyword arguments of every probe the boundary started.
    """
    calls: list[tuple[list[str], dict[str, object]]] = []

    def run(
        argv: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        """Record the vector and return the fixed result."""
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess([], code, stdout="out", stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    return calls


@pytest.mark.parametrize(
    "argv",
    [
        [
            "systemctl",
            "--user",
            "show",
            "lody-daemon.service",
            f"--property={command_api.SERVICE_PROPERTIES}",
        ],
        command_api.ENGINE_JOURNAL,
        [
            "journalctl",
            "--user",
            command_api.LODY_JOURNAL_MARKER,
            "_PID=4242",
            *command_api.LODY_JOURNAL_TAIL,
        ],
        command_api.CLEANUP_JOURNAL,
        [sys.executable, "-P", "-m", BUILDLIMITS_MODULE, "--json"],
        [
            sys.executable,
            "-P",
            "-m",
            CARGO_MODULE,
            "--json",
            "--timeout",
            "3",
        ],
    ],
    ids=[
        "owner-properties",
        "engine-journal",
        "lody-journal",
        "cleanup-journal",
        "companion",
        "timed-companion",
    ],
)
def test_fixed_probe_vectors_are_allowed(
    monkeypatch: pytest.MonkeyPatch,
    argv: list[str],
) -> None:
    """Every shape the dashboard builds reaches the probe unchanged."""
    calls = _allow(monkeypatch)

    assert command_api.run_probe(argv, 3) == (0, "out", False), (
        "an allowlisted probe must execute and report its output"
    )
    assert len(calls) == 1, "the boundary must start exactly one process"
    executed, options = calls[0]
    assert executed == argv, "the boundary must execute the validated vector"
    assert options["timeout"] == 3, "the boundary must pass the requested timeout"


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["rm", "-rf", "/"],
        [
            "systemctl",
            "--user",
            "show",
            "evil.service",
            f"--property={command_api.SERVICE_PROPERTIES}",
        ],
        ["systemctl", "show", "codegraph-engine.service", "--property=Id"],
        ["systemctl", "--user", "restart", "lody-daemon.service"],
        [
            "/usr/bin/systemctl",
            "--user",
            "show",
            "lody-daemon.service",
            f"--property={command_api.SERVICE_PROPERTIES}",
        ],
        [
            "journalctl",
            "--user",
            command_api.LODY_JOURNAL_MARKER,
            "_PID=\u00b2",
            *command_api.LODY_JOURNAL_TAIL,
        ],
        [
            "journalctl",
            "--user",
            command_api.LODY_JOURNAL_MARKER,
            "_PID=" + "9" * 5000,
            *command_api.LODY_JOURNAL_TAIL,
        ],
        [
            "journalctl",
            "--user",
            command_api.LODY_JOURNAL_MARKER,
            "_PID=\u0664\u0662",
            *command_api.LODY_JOURNAL_TAIL,
        ],
        [
            "journalctl",
            "--user",
            command_api.LODY_JOURNAL_MARKER,
            "_PID=0",
            *command_api.LODY_JOURNAL_TAIL,
        ],
        [
            "journalctl",
            "--user",
            command_api.LODY_JOURNAL_MARKER,
            "_PID=abc",
            *command_api.LODY_JOURNAL_TAIL,
        ],
        [
            "journalctl",
            "--user",
            command_api.LODY_JOURNAL_MARKER,
            "_PID=4242",
            *command_api.LODY_JOURNAL_TAIL,
            "--all",
        ],
        [*command_api.ENGINE_JOURNAL[:-4], "-n", "5000", "-o", "json"],
        [
            "journalctl",
            "--user",
            "-u",
            "evil.service",
            "--no-pager",
            "-n",
            "60",
            "-o",
            "json",
        ],
        [sys.executable, "-P", "-m", "sysdoctor.other_tool", "--json"],
        [sys.executable, "-m", BUILDLIMITS_MODULE, "--json"],
        [sys.executable, "-P", "-c", "print(1)", "--json"],
        [sys.executable, "-P", "-m", "buildlimits_cli", "--json"],
        [
            sys.executable,
            "-P",
            "-m",
            CARGO_MODULE,
            "--json",
            "--timeout",
            "-1",
        ],
        [
            sys.executable,
            "-P",
            "-m",
            CARGO_MODULE,
            "--json",
            "--all",
        ],
    ],
    ids=[
        "empty",
        "unrelated-program",
        "widened-unit",
        "widened-property",
        "mutating-systemctl",
        "path-prefixed-systemctl",
        "superscript-pid",
        "oversized-pid",
        "non-ascii-pid",
        "zero-pid",
        "non-numeric-pid",
        "extended-lody-journal",
        "widened-engine-journal",
        "widened-cleanup-journal",
        "other-companion",
        "cwd-on-import-path",
        "inline-code",
        "module-outside-package",
        "negative-timeout",
        "extra-companion-argument",
    ],
)
def test_unreviewed_vectors_are_rejected_before_execution(
    monkeypatch: pytest.MonkeyPatch,
    argv: list[str],
) -> None:
    """A vector outside the allowlist reports unavailable without a process."""

    def refuse(*_args: object, **_kwargs: object) -> object:
        """Fail the test if the boundary starts a process."""
        pytest.fail("a rejected probe vector must not start a process")

    monkeypatch.setattr(subprocess, "run", refuse)

    assert command_api.run_probe(argv, 3) == (-1, "", False), (
        "a rejected vector must report an unavailable probe"
    )


def test_command_reports_only_the_exit_status_and_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The two-value wrapper drops the complaint flag."""
    _allow(monkeypatch, code=1)

    assert command_api.command(
        [
            "journalctl",
            "--user",
            command_api.LODY_JOURNAL_MARKER,
            "_PID=4242",
            *command_api.LODY_JOURNAL_TAIL,
        ],
        3,
    ) == (1, "out"), "the wrapper must keep the status and output"


def test_companion_command_builds_an_allowlisted_vector(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The shared builder must produce exactly the shape the allowlist accepts."""
    calls = _allow(monkeypatch)
    argv = command_api.companion_command(BUILDLIMITS_MODULE, "--timeout", "3")

    assert argv == [
        sys.executable,
        "-P",
        "-m",
        BUILDLIMITS_MODULE,
        "--json",
        "--timeout",
        "3",
    ], "the companion must run isolated from the working directory"
    assert command_api.run_probe(argv, 3) == (0, "out", False), (
        "the builder's vector must pass the allowlist"
    )
    assert [call[0] for call in calls] == [argv], "the vector must run unchanged"
