"""Check the translation of systemd's unit properties into timer values."""

import pytest

import sysdoctor.host as host_api
import sysdoctor.timers as timers_api

WHEN = "Fri 2027-01-01 03:00:05 UTC"


def _pair(
    service: dict[str, str], timer: dict[str, str]
) -> tuple[timers_api.Service, timers_api.Timer]:
    """Translate one answered service and timer."""
    found = host_api.timer_units({"a.service": service, "a.timer": timer}, "a")
    service_found, timer_found = found
    assert service_found, "the service was answered"
    assert timer_found, "the timer was answered"
    return service_found, timer_found


@pytest.mark.parametrize(
    ("state", "activity"),
    [
        ("inactive", "IDLE"),
        ("reloading", "IDLE"),
        ("failed", "FAILED"),
        ("activating", "RUNNING"),
        ("active", "RUNNING"),
        ("deactivating", "RUNNING"),
    ],
)
def test_the_active_state_says_what_the_service_is_doing(
    state: str, activity: str
) -> None:
    """A oneshot is mid-run from activation until it has deactivated."""
    service, _ = _pair({"ActiveState": state}, {"ActiveState": state})
    assert (service.activity.name, service.state_word) == (activity, state), state


@pytest.mark.parametrize(
    ("word", "load"),
    [("loaded", "LOADED"), ("not-found", "NOT_FOUND"), ("masked", "OTHER")],
)
def test_the_load_state_is_kept_with_its_word(word: str, load: str) -> None:
    """Both units report whether their definition was found."""
    service, timer = _pair({"LoadState": word}, {"LoadState": word})
    assert (service.load.name, service.load_word) == (load, word), word
    assert (timer.load.name, timer.load_word) == (load, word), word


@pytest.mark.parametrize(
    ("word", "autostart"),
    [
        ("enabled", "PERSISTENT"),
        ("enabled-runtime", "UNTIL_REBOOT"),
        ("disabled", "OFF"),
        ("", "OFF"),
    ],
)
def test_the_unit_file_state_says_how_long_autostart_lasts(
    word: str, autostart: str
) -> None:
    """Only a persistent or runtime enablement starts the timer."""
    _, timer = _pair({"Id": "a.service"}, {"UnitFileState": word})
    assert (timer.autostart.name, timer.autostart_word) == (autostart, word), word


def test_every_other_property_is_carried_across() -> None:
    """Nothing the row prints, or the sweep lookup needs, is lost."""
    service, timer = _pair(
        {
            "Result": "success",
            "ExecMainStatus": "0",
            "InvocationID": "0f" * 16,
            "ExecMainStartTimestamp": WHEN,
            "ExecMainExitTimestamp": WHEN,
        },
        {"ActiveState": "active", "SubState": "waiting", "LastTriggerUSec": WHEN},
    )
    assert (service.has_success_result, service.has_zero_exit) == (True, True), service
    assert (service.invocation, service.started, service.finished) == (
        "0f" * 16,
        WHEN,
        WHEN,
    ), service
    assert (service.result_word, service.exit_word) == ("success", "0"), service
    assert (timer.is_active, timer.substate_word, timer.last_trigger) == (
        True,
        "waiting",
        WHEN,
    ), timer


def test_an_absent_property_has_no_word() -> None:
    """A word the manager did not give stays apart from an empty one."""
    service, timer = _pair({"Id": "a.service"}, {"Id": "a.timer"})
    assert (service.load_word, service.result_word, timer.state_word) == (
        None,
        None,
        None,
    ), (service, timer)
    assert (service.has_success_result, service.has_zero_exit, timer.is_active) == (
        False,
        False,
        False,
    ), "nothing unsaid counts in a unit's favour"


def test_a_unit_the_manager_did_not_answer_about_is_none() -> None:
    """A failed probe is not an absent unit."""
    assert host_api.timer_units({}, "a") == (None, None), "neither was answered"
