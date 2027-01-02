"""Decide a user timer's health, and which summary tells the last sweep.

``assess`` judges a oneshot service and its timer from plain values, which
``host`` translates from the manager's properties. The words carried beside
those values are for ``timer_report`` to print; no rule here reads them.

The stale-scratch sweep ends each run with one summary, which also says whether
it was a dry run. A summary is that run's only when it carries the service's
invocation identifier. Times cannot tell: a start is given in whole seconds,
and the journal may have lost the run's line and kept an earlier one from the
same second. ``timer_journal`` reads the summaries.
"""

import dataclasses
import enum
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc


class Load(enum.Enum):
    """Whether the manager has a unit's definition."""

    LOADED = enum.auto()
    NOT_FOUND = enum.auto()
    OTHER = enum.auto()


class Activity(enum.Enum):
    """What a service is doing."""

    RUNNING = enum.auto()
    FAILED = enum.auto()
    IDLE = enum.auto()


class Autostart(enum.Enum):
    """How far a timer's enablement lasts."""

    PERSISTENT = enum.auto()
    UNTIL_REBOOT = enum.auto()
    OFF = enum.auto()


@dataclasses.dataclass(frozen=True, slots=True)
class Service:
    """A oneshot service as the manager reports it.

    Each ``_word`` is the manager's own, or ``None`` when it gave none.
    ``started`` and ``finished`` are the printed times of its last run.
    """

    load: Load
    activity: Activity
    has_success_result: bool
    has_zero_exit: bool
    invocation: str = ""
    load_word: str | None = None
    state_word: str | None = None
    result_word: str | None = None
    exit_word: str | None = None
    started: str | None = None
    finished: str | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class Timer:
    """A timer as the manager reports it, worded as ``Service`` is."""

    load: Load
    is_active: bool
    autostart: Autostart
    load_word: str | None = None
    state_word: str | None = None
    substate_word: str | None = None
    autostart_word: str | None = None
    last_trigger: str | None = None


class Health(enum.Enum):
    """What may be said of a timer and its service."""

    UNAVAILABLE = enum.auto()
    NOT_INSTALLED = enum.auto()
    WARNING = enum.auto()
    RUNNING = enum.auto()
    NO_RUN = enum.auto()
    HEALTHY = enum.auto()


class UnitKind(enum.Enum):
    """Which of the pair a warning is about."""

    SERVICE = enum.auto()
    TIMER = enum.auto()


@dataclasses.dataclass(frozen=True, slots=True)
class NotLoaded:
    """A unit whose definition the manager has not loaded."""

    kind: UnitKind
    load_word: str | None


@dataclasses.dataclass(frozen=True, slots=True)
class TimerInactive:
    """A timer that is not waiting to fire."""

    state_word: str | None


@dataclasses.dataclass(frozen=True, slots=True)
class AutostartOff:
    """A timer that the next login will not start."""

    autostart_word: str | None


@dataclasses.dataclass(frozen=True, slots=True)
class EnabledUntilReboot:
    """A timer whose enablement a reboot forgets."""


@dataclasses.dataclass(frozen=True, slots=True)
class ServiceFailed:
    """A service that failed, or whose last run did not succeed."""

    state_word: str | None
    result_word: str | None
    exit_word: str | None


@dataclasses.dataclass(frozen=True, slots=True)
class NonzeroExit:
    """A last run that ended with a status other than zero."""

    exit_word: str | None


@dataclasses.dataclass(frozen=True, slots=True)
class NeverTriggered:
    """A timer with no recorded trigger."""


type TimerWarning = (
    NotLoaded
    | TimerInactive
    | AutostartOff
    | EnabledUntilReboot
    | ServiceFailed
    | NonzeroExit
    | NeverTriggered
)


@dataclasses.dataclass(frozen=True, slots=True)
class RunningSince:
    """The run under way."""

    started: str | None


@dataclasses.dataclass(frozen=True, slots=True)
class NoResult:
    """A success that the manager reports for a run it does not record."""


@dataclasses.dataclass(frozen=True, slots=True)
class LastRun:
    """How the last run ended, and when."""

    result_word: str | None
    exit_word: str | None
    finished: str | None


@dataclasses.dataclass(frozen=True, slots=True)
class Detail:
    """What is shown of two loaded units beside their health."""

    state_word: str | None
    substate_word: str | None
    run: RunningSince | NoResult | LastRun
    last_trigger: str | None


@dataclasses.dataclass(frozen=True, slots=True)
class Assessment:
    """A timer's health, why, and whether its service's run succeeded.

    ``has_succeeded`` holds for a loaded service with a finished, successful
    run, whatever the timer's state. ``detail`` is ``None`` unless both units
    are loaded.
    """

    health: Health
    warnings: tuple[TimerWarning, ...] = ()
    detail: Detail | None = None
    has_succeeded: bool = False
    invocation: str = ""


def _has_succeeded(service: Service | None) -> bool:
    """Report whether a loaded service records a finished, successful run.

    Returns
    -------
    bool
        Whether all of that holds.
    """
    # A restarted manager reports success for a unit it has not run.
    return bool(
        service
        and service.finished
        and service.load is Load.LOADED
        and service.has_success_result
    )


def _timer_warnings(timer: Timer) -> list[TimerWarning]:
    """Collect what is wrong with the timer itself.

    Returns
    -------
    list[TimerWarning]
        The timer's warnings, in reading order.
    """
    warnings: list[TimerWarning] = []
    if not timer.is_active:
        warnings.append(TimerInactive(timer.state_word))
    match timer.autostart:
        case Autostart.OFF:
            warnings.append(AutostartOff(timer.autostart_word))
        case Autostart.UNTIL_REBOOT:
            warnings.append(EnabledUntilReboot())
    return warnings


def _service_warnings(service: Service) -> list[TimerWarning]:
    """Collect what is wrong with the service or its last run.

    Returns
    -------
    list[TimerWarning]
        The failure, or the exit status, if either is at fault.
    """
    is_running = service.activity is Activity.RUNNING
    has_failed = service.activity is Activity.FAILED or not (
        is_running or service.has_success_result
    )
    if has_failed:
        words = (service.state_word, service.result_word, service.exit_word)
        return [ServiceFailed(*words)]
    if is_running or service.has_zero_exit:
        return []
    return [NonzeroExit(service.exit_word)]


def _run(service: Service) -> RunningSince | NoResult | LastRun:
    """Say which run is to be shown.

    Returns
    -------
    RunningSince | NoResult | LastRun
        The run under way, the last one, or that none is recorded.
    """
    if service.activity is Activity.RUNNING:
        return RunningSince(service.started)
    if not service.finished and service.has_success_result:
        return NoResult()
    return LastRun(service.result_word, service.exit_word, service.finished)


def _loaded_health(
    service: Service, timer: Timer
) -> tuple[Health, tuple[TimerWarning, ...]]:
    """Judge two loaded units.

    Returns
    -------
    tuple[Health, tuple[TimerWarning, ...]]
        The pair's health and the reasons for a warning.
    """
    is_running = service.activity is Activity.RUNNING
    warnings = _timer_warnings(timer) + _service_warnings(service)
    if not (timer.last_trigger or is_running):
        warnings.append(NeverTriggered())
    if warnings:
        return Health.WARNING, tuple(warnings)
    if is_running:
        return Health.RUNNING, ()
    return (Health.HEALTHY if service.finished else Health.NO_RUN), ()


def assess(service: Service | None, timer: Timer | None) -> Assessment:
    """Judge a oneshot service and its timer.

    Parameters
    ----------
    service : Service | None
        The service, or ``None`` when the manager did not answer for it.
    timer : Timer | None
        The timer, likewise.

    Returns
    -------
    Assessment
        Unavailable without both answers, not installed when neither unit
        exists, a warning for a unit that is not loaded, and otherwise the
        health of the pair.

    Examples
    --------
    >>> assess(None, None).health.name
    'UNAVAILABLE'
    """
    base = Assessment(
        Health.UNAVAILABLE,
        has_succeeded=_has_succeeded(service),
        invocation=service.invocation if service else "",
    )
    if service is None or timer is None:
        return base
    pair = ((UnitKind.SERVICE, service), (UnitKind.TIMER, timer))
    unloaded = tuple(
        NotLoaded(kind, unit.load_word)
        for kind, unit in pair
        if unit.load is not Load.LOADED
    )
    if service.load is timer.load is Load.NOT_FOUND:
        return dataclasses.replace(base, health=Health.NOT_INSTALLED)
    if unloaded:
        return dataclasses.replace(base, health=Health.WARNING, warnings=unloaded)
    health, warnings = _loaded_health(service, timer)
    detail = Detail(
        timer.state_word, timer.substate_word, _run(service), timer.last_trigger
    )
    return dataclasses.replace(base, health=health, warnings=warnings, detail=detail)


@dataclasses.dataclass(frozen=True, slots=True)
class SweepRun:
    """What one sweep run removed, or would have removed."""

    is_dry: bool
    directories: int
    size_bytes: int


@dataclasses.dataclass(frozen=True, slots=True)
class Summary:
    """One run's summary, with the identifier of the run that wrote it."""

    invocation: str | None
    run: SweepRun


class Unknown(enum.Enum):
    """Why the last run's summary cannot be named."""

    NO_IDENTITY = enum.auto()
    NO_JOURNAL = enum.auto()
    NO_SUMMARY = enum.auto()


def last_run(
    invocation: str,
    read_summaries: cabc.Callable[[], cabc.Sequence[Summary] | None],
) -> SweepRun | Unknown:
    """Find the summary that the sweep's last invocation wrote.

    Parameters
    ----------
    invocation : str
        The identifier of the service's last run, empty when unreadable.
    read_summaries : collections.abc.Callable
        Gives the journal's summaries, oldest first, or ``None`` when it could
        not be read. It is not called without an identifier to match.

    Returns
    -------
    SweepRun | Unknown
        The run's own summary, or why there is none to name.

    Examples
    --------
    >>> last_run("", list).name
    'NO_IDENTITY'
    """
    if not invocation:
        return Unknown.NO_IDENTITY
    summaries = read_summaries()
    if summaries is None:
        return Unknown.NO_JOURNAL
    own = (item.run for item in reversed(summaries) if item.invocation == invocation)
    return next(own, Unknown.NO_SUMMARY)
