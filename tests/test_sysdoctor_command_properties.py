"""Check the probe allowlist invariants over generated vectors.

The parametrized tables in ``test_sysdoctor_command`` name representative
vectors. These properties check the boundary's own rule instead: every
arbitrary, plausible or mutated vector is accepted exactly when an
independently pinned model of the allowlist accepts it, each fixed probe is
accepted, and a refusal reports an unavailable probe without starting a
process.

The contract values below are written out literally rather than read from the
module under test, so a change to a unit name, property list or journal shape
fails here instead of moving the oracle with the implementation.
"""

import string
import sys
from unittest import mock

from hypothesis import given
from hypothesis import strategies as st

import sysdoctor.command as command_api

# Pinned copies of the boundary's published contract.
PROPERTIES = (
    "Id,ActiveState,SubState,LoadState,MainPID,ControlGroup,MemoryCurrent,"
    "MemoryHigh,MemoryMax,MemorySwapCurrent,TasksCurrent,TasksMax,"
    "ExecMainStartTimestamp,ExecMainExitTimestamp,ExecMainCode,ExecMainStatus,"
    "Result,UnitFileState,LastTriggerUSec,NextElapseUSecRealtime"
)
UNITS = (
    "lody-daemon.service",
    "codegraph-engine.service",
    "buildlimits-supervisor.service",
    "buildlimits-sccache.service",
    "buildlimits-compilers.slice",
    "rust-cleanup.service",
    "rust-cleanup.timer",
)
ENGINE_JOURNAL = (
    "sudo",
    "-n",
    "--",
    "/usr/bin/journalctl",
    "--system",
    "-u",
    "codegraph-engine.service",
    "--since",
    "-5min",
    "--no-pager",
    "-n",
    "30",
    "-o",
    "json",
)
LODY_MARKER = "_SYSTEMD_USER_UNIT=lody-daemon.service"
LODY_TAIL = (
    "--grep",
    r"\[event-loop\]",
    "--no-pager",
    "-n",
    "2000",
    "-o",
    "json",
    "--output-fields=MESSAGE",
)
CLEANUP_JOURNAL = (
    "journalctl",
    "--user",
    "-u",
    "rust-cleanup.service",
    "--no-pager",
    "-n",
    "60",
    "-o",
    "json",
)
OOM_JOURNAL = (
    "journalctl",
    "--user",
    "--since",
    "yesterday",
    "MESSAGE_ID=fe6faa94e7774663a0da52717891d8ef",
    "+",
    "_COMM=systemd",
    "CODE_FUNC=invoke_main_loop",
    "--no-pager",
    "-n",
    "2000",
    "-o",
    "json",
    "--output-fields=MESSAGE,USER_UNIT",
)
COMPANIONS = ("sysdoctor.buildlimits_cli", "sysdoctor.cargo_cache")
MAX_PID_DIGITS = 10

FIXED_VECTORS = (
    ("systemctl", "--user", "show", "lody-daemon.service", f"--property={PROPERTIES}"),
    ENGINE_JOURNAL,
    ("journalctl", "--user", LODY_MARKER, "_PID=4242", *LODY_TAIL),
    CLEANUP_JOURNAL,
    OOM_JOURNAL,
)

# Tokens must be able to spell the real executables and option names.
PRINTABLE = st.text(
    alphabet=string.printable.replace("\x0b", "").replace("\x0c", ""),
    max_size=300,
)
TOKENS = st.lists(PRINTABLE, max_size=12)

# A unit the boundary must not learn to accept just because a generator
# happened to sample only reviewed names.
UNREVIEWED_UNITS = ("rogue.service", "evil.slice")
PIDS = st.builds(
    lambda value: f"_PID={value}",
    st.text(alphabet=string.digits, max_size=4),
)


def _systemctl_vector() -> st.SearchStrategy[list[str]]:
    """Generate a plausible ``systemctl`` property read."""
    return st.builds(
        lambda scope, unit, extra: [
            "systemctl",
            *(["--user"] if scope else []),
            "show",
            unit,
            f"--property={PROPERTIES}",
            *extra,
        ],
        st.booleans(),
        st.sampled_from((*UNITS, *UNREVIEWED_UNITS)),
        st.lists(PRINTABLE, max_size=2),
    )


def _journal_vector() -> st.SearchStrategy[list[str]]:
    """Generate a plausible owner journal read with a PID selector."""
    return st.builds(
        lambda pid, extra: [
            "journalctl",
            "--user",
            LODY_MARKER,
            pid,
            *LODY_TAIL,
            *extra,
        ],
        PIDS,
        st.lists(PRINTABLE, max_size=2),
    )


def _companion_vector() -> st.SearchStrategy[list[str]]:
    """Generate a plausible installed-companion invocation."""
    return st.builds(
        lambda name, timeout: [
            sys.executable,
            "-P",
            "-m",
            name,
            "--json",
            "--timeout",
            timeout,
        ],
        st.sampled_from(COMPANIONS),
        st.one_of(st.integers(-5, 40).map(str), PRINTABLE),
    )


def _mutate(vector: list[str]) -> st.SearchStrategy[list[str]]:
    """Replace, insert or remove one argument of a valid vector."""
    positions = st.integers(0, max(len(vector) - 1, 0))

    def replace(at: int, token: str) -> list[str]:
        """Replace one argument."""
        return [*vector[:at], token, *vector[at + 1 :]]

    def insert(at: int, token: str) -> list[str]:
        """Insert one argument."""
        return [*vector[:at], token, *vector[at:]]

    def remove(at: int) -> list[str]:
        """Remove one argument."""
        return [*vector[:at], *vector[at + 1 :]]

    return st.one_of(
        st.builds(replace, positions, PRINTABLE),
        st.builds(insert, positions, PRINTABLE),
        st.builds(remove, positions),
    )


FIXED_LISTS: st.SearchStrategy[list[str]] = st.sampled_from(FIXED_VECTORS).map(list)

VALID_VECTORS = st.one_of(
    FIXED_LISTS,
    _systemctl_vector(),
    _journal_vector(),
    _companion_vector(),
)

MUTATED_VECTORS = FIXED_LISTS.flatmap(_mutate)


def _allows_without_running(argv: list[str]) -> bool:
    """Evaluate the allowlist with the process boundary refusing to run.

    Returns
    -------
    bool
        Whether the boundary accepts the vector.
    """
    spy = mock.MagicMock(side_effect=AssertionError("refused vector executed"))
    with mock.patch.object(command_api.subprocess, "run", spy):
        allowed = command_api._is_allowed(argv)
        if not allowed:
            assert command_api.run_probe(argv, 3) == (-1, "", False), (
                "a refused vector must report an unavailable probe"
            )
    spy.assert_not_called()
    return allowed


@given(argv=TOKENS)
def test_arbitrary_vectors_follow_the_pinned_model(argv: list[str]) -> None:
    """An arbitrary vector is accepted exactly when the pinned model allows it."""
    expected = _expected(argv)

    assert _allows_without_running(argv) is expected, (
        f"{argv!r} acceptance must follow the pinned allowlist contract"
    )


@given(argv=MUTATED_VECTORS)
def test_mutations_of_valid_vectors_follow_the_pinned_model(
    argv: list[str],
) -> None:
    """Replacing, inserting or removing one argument never widens the boundary."""
    expected = _expected(argv)

    assert _allows_without_running(argv) is expected, (
        f"{argv!r} acceptance must follow the pinned allowlist contract"
    )


@given(argv=VALID_VECTORS)
def test_plausible_vectors_are_decided_by_the_pinned_model(argv: list[str]) -> None:
    """A near-valid vector's acceptance follows the pinned contract."""
    expected = _expected(argv)

    assert _allows_without_running(argv) is expected, (
        f"{argv!r} acceptance must follow the pinned allowlist contract"
    )


def test_every_pinned_fixed_vector_is_accepted() -> None:
    """The published vectors are the ones the boundary must run."""
    for vector in FIXED_VECTORS:
        argv = list(vector)
        assert _allows_without_running(argv), f"{argv!r} must be accepted"
        assert _expected(argv), f"{argv!r} must be accepted by the model too"


def _expected(argv: list[str]) -> bool:
    """Model the allowlist's requirements for one generated vector.

    Returns
    -------
    bool
        Whether the pinned contract accepts the vector.
    """
    if not argv:
        return False
    match argv[0]:
        case "systemctl":
            return _expected_systemctl(argv)
        case "journalctl":
            return _expected_journal(argv)
        case "sudo":
            return tuple(argv) == ENGINE_JOURNAL
        case _:
            return _expected_companion(argv)


def _expected_systemctl(argv: list[str]) -> bool:
    """Model the fixed unit-property read."""
    rest = argv[1:]
    rest = rest[1:] if rest[:1] == ["--user"] else rest
    if len(rest) < 3 or rest[0] != "show":
        return False
    if rest[-1] != f"--property={PROPERTIES}":
        return False
    return all(unit in UNITS for unit in rest[1:-1])


def _expected_journal(argv: list[str]) -> bool:
    """Model the three fixed owner-journal reads."""
    if tuple(argv) in {CLEANUP_JOURNAL, OOM_JOURNAL}:
        return True
    if argv[:3] != ["journalctl", "--user", LODY_MARKER]:
        return False
    rest = argv[3:]
    if not rest or not _expected_pid(rest[0]):
        return False
    return tuple(rest[1:]) == LODY_TAIL


def _expected_pid(argument: str) -> bool:
    """Model the live-PID selector contract."""
    prefix = "_PID="
    if not argument.startswith(prefix):
        return False
    return _expected_digits(argument[len(prefix) :])


def _expected_digits(value: str) -> bool:
    """Model the accepted PID value."""
    if not value.isascii() or not value.isdecimal():
        return False
    if len(value) > MAX_PID_DIGITS:
        return False
    return int(value) != 0


def _expected_companion(argv: list[str]) -> bool:
    """Model the installed-companion invocation contract."""
    if len(argv) < 5 or argv[0] != sys.executable:
        return False
    if argv[1:3] != ["-P", "-m"] or argv[3] not in COMPANIONS:
        return False
    if argv[4] != "--json":
        return False
    return _expected_companion_options(argv)


def _expected_companion_options(argv: list[str]) -> bool:
    """Model the optional timeout argument of a companion invocation."""
    if len(argv) == 5:
        return True
    if len(argv) != 7 or argv[5] != "--timeout":
        return False
    try:
        return float(argv[6]) > 0
    except ValueError:
        return False


@given(value=st.text(alphabet=string.digits, min_size=1, max_size=12))
def test_pid_selectors_accept_only_bounded_non_zero_digits(value: str) -> None:
    """A live PID selector is ASCII decimal, non-zero and length-bounded."""
    accepted = command_api._is_live_pid(f"_PID={value}")

    assert accepted is _expected_digits(value), (
        f"_PID={value} acceptance must follow the pinned contract"
    )


@given(value=st.text(max_size=12))
def test_pid_selectors_never_accept_unusable_text(value: str) -> None:
    """Acceptance alone must be sufficient for a safe selector."""
    if not command_api._is_live_pid(f"_PID={value}"):
        return

    assert value.isascii(), f"_PID={value} was accepted but is not ASCII"
    assert value.isdecimal(), f"_PID={value} was accepted but is not decimal digits"
    assert int(value) != 0, f"_PID={value} was accepted but names no process"
    assert len(value) <= MAX_PID_DIGITS, (
        f"_PID={value} was accepted but exceeds the digit bound"
    )


@given(value=st.one_of(st.floats(), PRINTABLE))
def test_timeout_selectors_accept_only_positive_numbers(value: object) -> None:
    """A timeout selector is any positive number; range checks happen later.

    Infinity is positive, so the helper accepts it. The dashboard bounds the
    value separately with `MAX_PROBE_TIMEOUT_SECONDS` in
    `sysdoctor_dashboard`; this property pins only the helper's own contract.
    """
    accepted = command_api._is_timeout(str(value))

    try:
        numeric = float(str(value))
    except ValueError:
        assert not accepted, f"{value!r} is not a number"
        return
    assert accepted is (numeric > 0), f"{value!r} acceptance must follow its sign"
