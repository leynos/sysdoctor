"""Hold the healthy and absent states of a timer to all of their parts.

A pair is healthy only when every part of the service and timer says so, and
not installed only when the manager says that neither unit exists.
"""

import dataclasses
import typing as typ

import pytest
from hypothesis import Phase, example, given, settings
from hypothesis import strategies as st

import sysdoctor.timers as timers_api
from sysdoctor.timers import Health, Load

if typ.TYPE_CHECKING:
    import collections.abc as cabc

type _Assess = cabc.Callable[
    [timers_api.Service | None, timers_api.Timer | None], timers_api.Assessment
]
type _Claims = cabc.Callable[[timers_api.Service | None, timers_api.Timer | None], bool]

# Each judged part of the two units: its healthy value first, then the others.
SERVICE = {
    "load": (Load.LOADED, Load.NOT_FOUND, Load.OTHER),
    "activity": (
        timers_api.Activity.IDLE,
        timers_api.Activity.FAILED,
        timers_api.Activity.RUNNING,
    ),
    "has_success_result": (True, False),
    "has_zero_exit": (True, False),
    "finished": ("then", None),
}
TIMER = {
    "load": (Load.LOADED, Load.NOT_FOUND, Load.OTHER),
    "is_active": (True, False),
    "autostart": (
        timers_api.Autostart.PERSISTENT,
        timers_api.Autostart.OFF,
        timers_api.Autostart.UNTIL_REBOOT,
    ),
    "last_trigger": ("then", None),
}
GOOD_SERVICE = timers_api.Service(
    load=Load.LOADED,
    activity=timers_api.Activity.IDLE,
    has_success_result=True,
    has_zero_exit=True,
    finished="then",
)
GOOD_TIMER = timers_api.Timer(
    load=Load.LOADED,
    is_active=True,
    autostart=timers_api.Autostart.PERSISTENT,
    last_trigger="then",
)


def _drawn(
    good: timers_api.Service | timers_api.Timer, table: dict
) -> st.SearchStrategy:
    """Draw each part, leaning to its healthy value so that many are healthy."""
    changes = st.fixed_dictionaries({
        key: st.just(values[0]) | st.sampled_from(values)
        for key, values in table.items()
    })
    return changes.map(lambda parts: dataclasses.replace(good, **parts))


def _expected(
    service: timers_api.Service | None, timer: timers_api.Timer | None
) -> str:
    """Say which of the states that matter here these parts describe."""
    if service is None or timer is None:
        return "unavailable"
    if service.load is timer.load is Load.NOT_FOUND:
        return "not installed"
    # Healthy is every part at its healthy value, and nothing less.
    return "healthy" if (service, timer) == (GOOD_SERVICE, GOOD_TIMER) else "other"


def _observed(found: timers_api.Assessment) -> str:
    """Name the state that an assessment reports."""
    named = {
        Health.UNAVAILABLE: "unavailable",
        Health.NOT_INSTALLED: "not installed",
        Health.HEALTHY: "healthy",
    }
    return named.get(found.health, "other")


def _service(**parts: object) -> timers_api.Service:
    """Give a healthy service with these parts changed."""
    return dataclasses.replace(GOOD_SERVICE, **parts)


def _timer(**parts: object) -> timers_api.Timer:
    """Give a healthy timer with these parts changed."""
    return dataclasses.replace(GOOD_TIMER, **parts)


# One example for each planted fault below, each wrong in one way only.
_PINNED = (
    (GOOD_SERVICE, _timer(autostart=timers_api.Autostart.OFF)),
    (GOOD_SERVICE, _timer(is_active=False)),
    (GOOD_SERVICE, _timer(last_trigger=None)),
    (_service(has_zero_exit=False), GOOD_TIMER),
    (_service(finished=None), GOOD_TIMER),
    (_service(has_success_result=False), GOOD_TIMER),
    (GOOD_SERVICE, _timer(load=Load.NOT_FOUND)),
    (None, None),
)


def _check(assess: _Assess, phases: tuple[Phase, ...] = tuple(Phase)) -> None:
    """Require the health to follow from every part."""

    @settings(deadline=None, database=None, derandomize=True, phases=phases)
    @given(
        service=st.none() | _drawn(GOOD_SERVICE, SERVICE),
        timer=st.none() | _drawn(GOOD_TIMER, TIMER),
    )
    def check(
        service: timers_api.Service | None, timer: timers_api.Timer | None
    ) -> None:
        """Compare the assessment with what the parts describe."""
        found = assess(service, timer)
        assert _observed(found) == _expected(service, timer), (service, timer, found)

    for pinned in _PINNED:
        check = example(*pinned)(check)
    check()


def test_healthy_and_absent_follow_from_every_part() -> None:
    """Neither state is claimed on partial evidence."""
    _check(timers_api.assess)


def _overlooking(kind: str, part: str) -> _Assess:
    """Assess as if one part were always at its healthy value."""

    def assess(
        service: timers_api.Service | None, timer: timers_api.Timer | None
    ) -> timers_api.Assessment:
        """Overwrite the part before assessing."""
        pair = {"service": service, "timer": timer}
        table = SERVICE if kind == "service" else TIMER
        if pair[kind] is not None:
            pair[kind] = dataclasses.replace(pair[kind], **{part: table[part][0]})
        return timers_api.assess(pair["service"], pair["timer"])

    return assess


def _absent_if(claims: _Claims) -> _Assess:
    """Call a pair not installed whenever ``claims`` says so."""

    def assess(
        service: timers_api.Service | None, timer: timers_api.Timer | None
    ) -> timers_api.Assessment:
        """Claim absence before assessing."""
        if claims(service, timer):
            return timers_api.Assessment(Health.NOT_INSTALLED)
        return timers_api.assess(service, timer)

    return assess


def _either_is_absent(
    service: timers_api.Service | None, timer: timers_api.Timer | None
) -> bool:
    """Take half an installation for none."""
    return any(
        unit is not None and unit.load is Load.NOT_FOUND for unit in (service, timer)
    )


def _neither_answered(
    service: timers_api.Service | None, timer: timers_api.Timer | None
) -> bool:
    """Take a failed probe for absence."""
    return service is None and timer is None


@pytest.mark.parametrize(
    "fault",
    [
        _overlooking("timer", "autostart"),
        _overlooking("timer", "is_active"),
        _overlooking("timer", "last_trigger"),
        _overlooking("service", "has_zero_exit"),
        _overlooking("service", "finished"),
        _overlooking("service", "has_success_result"),
        _absent_if(_either_is_absent),
        _absent_if(_neither_answered),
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


@pytest.mark.parametrize(
    ("service", "has_succeeded"),
    [
        pytest.param(GOOD_SERVICE, True, id="finished-success"),
        pytest.param(_service(finished=None), False, id="no-finished-run"),
        pytest.param(_service(has_success_result=False), False, id="failed"),
        pytest.param(_service(load=Load.OTHER), False, id="not-loaded"),
        pytest.param(None, False, id="unanswered"),
    ],
)
def test_a_run_succeeded_only_if_a_loaded_service_finished_it_well(
    service: timers_api.Service | None, *, has_succeeded: bool
) -> None:
    """The timer's state has no say in whether the run succeeded."""
    for timer in (GOOD_TIMER, _timer(is_active=False), None):
        found = timers_api.assess(service, timer)
        assert found.has_succeeded is has_succeeded, (timer, found)


@pytest.mark.parametrize(
    ("service", "timer", "health", "warnings"),
    [
        pytest.param(
            _service(activity=timers_api.Activity.RUNNING),
            GOOD_TIMER,
            Health.RUNNING,
            (),
            id="running",
        ),
        pytest.param(
            _service(finished=None), GOOD_TIMER, Health.NO_RUN, (), id="no-run"
        ),
        pytest.param(
            GOOD_SERVICE,
            _timer(is_active=False, last_trigger=None),
            Health.WARNING,
            (timers_api.TimerInactive(None), timers_api.NeverTriggered()),
            id="in-reading-order",
        ),
        pytest.param(
            _service(has_zero_exit=False),
            GOOD_TIMER,
            Health.WARNING,
            (timers_api.NonzeroExit(None),),
            id="nonzero-exit",
        ),
        pytest.param(
            _service(load=Load.OTHER),
            _timer(load=Load.NOT_FOUND),
            Health.WARNING,
            (
                timers_api.NotLoaded(timers_api.UnitKind.SERVICE, None),
                timers_api.NotLoaded(timers_api.UnitKind.TIMER, None),
            ),
            id="not-loaded",
        ),
    ],
)
def test_the_assessment_gives_typed_reasons(
    service: timers_api.Service,
    timer: timers_api.Timer,
    health: timers_api.Health,
    warnings: tuple[timers_api.TimerWarning, ...],
) -> None:
    """Each state and reason is a value, not a sentence."""
    found = timers_api.assess(service, timer)
    assert (found.health, found.warnings) == (health, warnings), found
