"""Read the Lody worker's restarts from the supervisor's own log lines.

``lody daemon-runner`` restarts its worker without the unit restarting, so the
unit's properties never show it. The evidence is in ``~/.lody/logs``: the
runner's crash lines, and the worker's announcement that it will restart to
reclaim its heap. The functions here are pure; ``lody_instance`` reads the
logs, the journal and the cgroup counters.
"""

import dataclasses
import math
import operator
import re
import typing as typ

import sysdoctor.activity as activity_api

if typ.TYPE_CHECKING:
    import collections.abc as cabc

OOM_KILL = "OOM kill"
HEAP_BUDGET = "heap budget"
OOM_DURING_HEAP = "OOM kill during heap restart"
# How long before a crash line the kernel's kill may be journalled, and how long
# after it the service manager's note about that kill may still arrive.
OOM_LEAD_SECONDS = 10.0
OOM_LAG_SECONDS = 2.0
# The service manager repeats a unit's OOM notice as it finishes a reload.
RELOAD_ECHO_SECONDS = 1.0
# Only lines written by these components count, so that the same words quoted
# inside another log message are not mistaken for an event.
_PREFIX = r"^\S+ \[[A-Z]+\] "
CRASH = re.compile(
    _PREFIX + r"\[daemon-runner\] (?:\[[^\]]*\] )*"
    r"Worker crashed with exit code (\w{1,16}); retrying"
)
PLANNED = re.compile(
    _PREFIX + r"\[start\] .*Loro WebAssembly live heap stays over its limit"
    r".*then restarting"
)
STARTED = re.compile(_PREFIX + r"\[start\] Lody CLI v")


@dataclasses.dataclass(frozen=True, slots=True)
class Restart:
    """One restart of the worker: when it happened, in epoch seconds, and why."""

    at: float
    cause: str


@dataclasses.dataclass(frozen=True, slots=True)
class OomEvidence:
    """What shows that the kernel's OOM killer struck.

    ``kills`` are the journal's kill times. ``rose_during`` is the start and end
    of the sample window when the cgroup's ``oom_kill`` counter rose during it.
    """

    kills: cabc.Sequence[float] = ()
    rose_during: tuple[float, float] | None = None


def _exit_cause(code: str) -> str:
    """Name a crash by what the runner reported.

    Returns
    -------
    str
        ``exit code N`` for a status, or the runner's word, such as
        ``signal``.
    """
    return f"exit code {code}" if code.isdigit() else code


def _stamped_lines(text: str) -> list[tuple[float, str]]:
    """Date each distinct line, oldest first.

    Returns
    -------
    list[tuple[float, str]]
        Epoch seconds and the line. A line present in both a live log and its
        rotated archive appears once; undated lines are dropped.
    """
    stamped = []
    for line in dict.fromkeys(text.splitlines()):
        stamp = activity_api.line_timestamp(line)
        if stamp is not None:
            stamped.append((stamp, line))
    return sorted(stamped, key=operator.itemgetter(0))


def is_restart_line(line: str) -> bool:
    """Report whether a log line is one that ``parse_restarts`` reads.

    Parameters
    ----------
    line : str
        One log line.

    Returns
    -------
    bool
        Whether it records a crash, a planned restart or a worker start.

    Examples
    --------
    >>> is_restart_line("2026-01-02T03:04:05.000Z [INFO] [agent] done")
    False
    """
    return any(pattern.match(line) for pattern in (CRASH, PLANNED, STARTED))


def parse_restarts(text: str, since: float) -> list[Restart]:
    """Find the restarts that Lody's log lines record.

    A planned heap-budget restart counts once, however often it is announced
    and whether or not the runner also reports the exit as a crash; it is dated
    by that crash, or by the new worker's start. An announcement that no new
    worker has followed yet is not a restart.

    Parameters
    ----------
    text : str
        Log lines, each led by an ISO 8601 UTC timestamp.
    since : float
        Epoch seconds before which restarts are not returned.

    Returns
    -------
    list[Restart]
        Restarts at or after ``since``, oldest first.

    Examples
    --------
    >>> line = (
    ...     "2026-01-02T03:04:05.000Z [INFO] [daemon-runner] "
    ...     "Worker crashed with exit code 134; retrying in 1s"
    ... )
    >>> [restart.cause for restart in parse_restarts(line, 0.0)]
    ['exit code 134']
    """
    restarts = []
    announced: float | None = None
    for stamp, line in _stamped_lines(text):
        if crash := CRASH.match(line):
            cause = _exit_cause(crash[1]) if announced is None else HEAP_BUDGET
            restarts.append(Restart(stamp, cause))
            announced = None
        elif PLANNED.match(line):
            announced = stamp if announced is None else announced
        elif announced is not None and STARTED.match(line):
            restarts.append(Restart(stamp, HEAP_BUDGET))
            announced = None
    return [restart for restart in restarts if restart.at >= since]


def _was_oom(at: float, evidence: OomEvidence) -> bool:
    """Report whether the evidence places an OOM kill at this crash.

    A kill inside a window explains only a crash logged from just before the
    window opened until the usual lead time after it closed.

    Returns
    -------
    bool
        Whether a journalled kill, or the window in which the counter rose, is
        close enough to the crash.
    """
    kills = [(kill, kill) for kill in evidence.kills]
    if evidence.rose_during is not None:
        kills.append(evidence.rose_during)
    return any(
        first - OOM_LAG_SECONDS <= at <= last + OOM_LEAD_SECONDS
        for first, last in kills
    )


def genuine_kills(
    notices: cabc.Sequence[float],
    reloads: cabc.Sequence[float],
    known_from: float = -math.inf,
) -> list[float]:
    """Drop the OOM notices that a daemon-reload repeated.

    The service manager writes a unit's notice again as each reload finishes,
    so one that follows within ``RELOAD_ECHO_SECONDS`` is not a kill. A real
    kill in that second is lost with it.

    Parameters
    ----------
    notices : collections.abc.Sequence[float]
        Times of the unit's OOM notices, in epoch seconds.
    reloads : collections.abc.Sequence[float]
        Times at which reloads finished.
    known_from : float
        Time of the oldest record read when older ones were cut off. A notice
        this close after it may follow a reload that was not read.

    Returns
    -------
    list[float]
        The times of the notices that stand for kills.

    Examples
    --------
    >>> genuine_kills([100.05, 300.0], reloads=[100.0])
    [300.0]
    """
    return [
        notice
        for notice in notices
        if notice - known_from > RELOAD_ECHO_SECONDS
        and not any(0 <= notice - done <= RELOAD_ECHO_SECONDS for done in reloads)
    ]


def attribute(restarts: list[Restart], evidence: OomEvidence) -> list[Restart]:
    """Relabel the crashes that the OOM killer caused.

    Parameters
    ----------
    restarts : list[Restart]
        Restarts as the logs describe them.
    evidence : OomEvidence
        Journal and cgroup evidence of kills.

    Returns
    -------
    list[Restart]
        The same restarts. A kill explains a crash, and also a planned restart
        that had not finished when it struck.

    Examples
    --------
    >>> attribute([Restart(105.0, "signal")], OomEvidence(kills=(100.0,)))
    [Restart(at=105.0, cause='OOM kill')]
    """
    return [
        Restart(
            restart.at,
            OOM_DURING_HEAP if restart.cause == HEAP_BUDGET else OOM_KILL,
        )
        if _was_oom(restart.at, evidence)
        else restart
        for restart in restarts
    ]
