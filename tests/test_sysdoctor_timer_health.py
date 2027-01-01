"""Hold the healthy and absent states of both timers to all of their parts.

A row is healthy only when every part of the service and timer says so, and
``Not installed`` only when the manager says that neither unit exists.
"""

import typing as typ

import pytest
from hypothesis import Phase, example, given, settings
from hypothesis import strategies as st

import sysdoctor.host as host_api

if typ.TYPE_CHECKING:
    import collections.abc as cabc

STEMS = ("stale-scratch-sweep", "uv-cache-prune")
WHEN = "Fri 2027-01-01 03:00:05 UTC"

type _Units = dict[str, dict[str, str]]
type _Assess = cabc.Callable[[_Units, str], str]

# Each part of the two units: its healthy value first, then the others.
SERVICE = {
    "LoadState": ("loaded", "not-found", "masked", "error"),
    "ActiveState": ("inactive", "failed", "active", "activating", "deactivating"),
    "Result": ("success", "exit-code", "timeout", ""),
    "ExecMainStatus": ("0", "1", ""),
    "ExecMainExitTimestamp": (WHEN, ""),
}
TIMER = {
    "LoadState": ("loaded", "not-found", "masked", "error"),
    "ActiveState": ("active", "inactive", "failed"),
    "UnitFileState": ("enabled", "disabled", "enabled-runtime", ""),
    "LastTriggerUSec": (WHEN, ""),
}


def _healthy(**changes: str) -> dict[str, str]:
    """Give a healthy unit's parts, of both kinds, with these changed."""
    parts = {f"service_{key}": values[0] for key, values in SERVICE.items()}
    parts |= {f"timer_{key}": values[0] for key, values in TIMER.items()}
    return parts | changes


def _parts() -> st.SearchStrategy[dict[str, str]]:
    """Draw each part, leaning to its healthy value so that many are healthy."""
    kinds = (("service", SERVICE), ("timer", TIMER))
    return st.fixed_dictionaries({
        f"{kind}_{key}": st.just(values[0]) | st.sampled_from(values)
        for kind, table in kinds
        for key, values in table.items()
    })


def _units(parts: dict[str, str], answered: str, stem: str) -> _Units:
    """Build what the manager reports, for the units it answered about."""
    return {
        f"{stem}.{kind}": {
            key.removeprefix(f"{kind}_"): value
            for key, value in parts.items()
            if key.startswith(f"{kind}_")
        }
        for kind in ("service", "timer")
        if kind in answered
    }


def _expected(parts: dict[str, str], answered: str) -> str:
    """Say which of the states that matter here these parts describe."""
    if answered != "service timer":
        return "Unavailable"
    loads = (parts["service_LoadState"], parts["timer_LoadState"])
    if loads == ("not-found", "not-found"):
        return "Not installed"
    # Healthy is every part at its healthy value, and nothing less.
    return "Healthy" if parts == _healthy() else "other"


def _observed(row: str) -> str:
    """Name the state that a row reports."""
    named = ("Unavailable", "Not installed", "Healthy")
    return next((name for name in named if row.startswith(name)), "other")


# One example for each planted fault below, each wrong in one way only.
_PINNED = (
    (_healthy(timer_UnitFileState="disabled"), "service timer"),
    (_healthy(timer_ActiveState="inactive"), "service timer"),
    (_healthy(timer_LastTriggerUSec=""), "service timer"),
    (_healthy(service_ExecMainStatus="1"), "service timer"),
    (_healthy(service_ExecMainExitTimestamp=""), "service timer"),
    (_healthy(service_Result="timeout"), "service timer"),
    (_healthy(timer_LoadState="not-found"), "service timer"),
    (_healthy(), ""),
)


def _check(assess: _Assess, phases: tuple[Phase, ...] = tuple(Phase)) -> None:
    """Require the row's state to follow from every part."""

    @settings(deadline=None, database=None, derandomize=True, phases=phases)
    @given(
        parts=_parts(),
        answered=st.sampled_from(["service timer", "service timer", "service", ""]),
        stem=st.sampled_from(STEMS),
    )
    def check(parts: dict[str, str], answered: str, stem: str) -> None:
        """Compare the row with what the parts describe."""
        row = assess(_units(parts, answered, stem), stem)
        assert _observed(row) == _expected(parts, answered), f"{parts}: {row}"

    for pinned_parts, pinned_answered in _PINNED:
        for stem in STEMS:
            check = example(pinned_parts, pinned_answered, stem)(check)
    check()


def test_healthy_and_absent_follow_from_every_part() -> None:
    """Neither state is claimed on partial evidence."""
    _check(host_api.timer_health)


def _overlooking(kind: str, part: str) -> _Assess:
    """Assess as if one part were always at its healthy value."""
    table = SERVICE if kind == "service" else TIMER

    def assess(units: _Units, stem: str) -> str:
        """Overwrite the part before assessing."""
        name = f"{stem}.{kind}"
        if name in units:
            units |= {name: units[name] | {part: table[part][0]}}
        return host_api.timer_health(units, stem)

    return assess


def _absent_when_either_is(units: _Units, stem: str) -> str:
    """Call half an installation absent."""
    if any(unit.get("LoadState") == "not-found" for unit in units.values()):
        return "Not installed"
    return host_api.timer_health(units, stem)


def _absent_when_unanswered(units: _Units, stem: str) -> str:
    """Call a failed probe absent."""
    return host_api.timer_health(units, stem) if units else "Not installed"


@pytest.mark.parametrize(
    "fault",
    [
        _overlooking("timer", "UnitFileState"),
        _overlooking("timer", "ActiveState"),
        _overlooking("timer", "LastTriggerUSec"),
        _overlooking("service", "ExecMainStatus"),
        _overlooking("service", "ExecMainExitTimestamp"),
        _overlooking("service", "Result"),
        _absent_when_either_is,
        _absent_when_unanswered,
    ],
    ids=[
        "autostart",
        "timer-state",
        "last-trigger",
        "exit-status",
        "never-run",
        "result",
        "half-absent",
        "failed-probe",
    ],
)
def test_the_property_catches_a_faulty_rule(fault: _Assess) -> None:
    """Plant each way of claiming too much; its pinned example alone finds it."""
    with pytest.raises(AssertionError):
        _check(fault, phases=(Phase.explicit,))
