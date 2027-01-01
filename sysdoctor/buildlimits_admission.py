"""Read the admission facts from either shape of supervisor status document.

Supervisors with the readiness contract report an ``admission`` object. Older
ones list only the held ``groups`` and the ``queued`` requests, so counts are
derived from those lists. Every rule fails closed: a list that cannot be read
in full, or that contradicts ``held``, gives no count rather than a smaller one.

This module is pure. ``buildlimits`` and ``buildlimits_probe`` import it, and it
imports neither.
"""

import dataclasses
import typing as typ

# Lifecycle states of a held compiler group, keyed to their admission counter.
GROUP_COUNTERS = {
    "running": "running",
    "draining": "draining",
    "server-drain": "server_drain",
}


@dataclasses.dataclass(frozen=True, slots=True)
class Reported:
    """The producer's own ``admission`` value, untouched and unvalidated."""

    value: object


@dataclasses.dataclass(frozen=True, slots=True)
class Derived:
    """Counts tallied from an older document; ``None`` marks an unknown count."""

    running: int | None = None
    draining: int | None = None
    server_drain: int | None = None
    queued: int | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class Unavailable:
    """An older document whose lists support no count at all."""


type Admission = Reported | Derived | Unavailable


def is_counter(value: object) -> typ.TypeGuard[int]:
    """Recognize non-negative integer counters without accepting boolean flags.

    Parameters
    ----------
    value : object
        A counter decoded from JSON.

    Returns
    -------
    bool
        Whether the observation is an integer counter rather than a flag.

    Examples
    --------
    >>> is_counter(False)
    False
    >>> is_counter(0)
    True
    """
    if isinstance(value, bool):
        return False
    return isinstance(value, int) and value >= 0


def _records(value: object) -> list[dict] | None:
    """Accept a list only when every entry is a record that can be counted.

    Returns
    -------
    list[dict] | None
        The entries, or ``None`` when the value cannot be counted.
    """
    if not isinstance(value, list):
        return None
    records = [entry for entry in value if isinstance(entry, dict)]
    return records if len(records) == len(value) else None


def _group_counts(groups: object, held: object) -> dict[str, int]:
    """Count held groups by state, or nothing if the list cannot be trusted.

    The producer holds one token per group and reads both in one step, so a
    list whose length differs from ``held`` is not a measurement.

    Returns
    -------
    dict[str, int]
        One count per admission counter, or an empty mapping.
    """
    records = _records(groups)
    if records is None or len(records) != held:
        return {}
    states = [record.get("state") for record in records]
    if not all(isinstance(state, str) and state in GROUP_COUNTERS for state in states):
        return {}
    return {counter: states.count(state) for state, counter in GROUP_COUNTERS.items()}


def _queue_length(queued: object) -> int | None:
    """Count waiting requests only when every record names its request.

    Returns
    -------
    int | None
        The number of requests, or ``None`` when any record cannot be read.
    """
    records = _records(queued)
    if records is None:
        return None
    if not all(is_counter(record.get("request")) for record in records):
        return None
    return len(records)


def read_admission(data: dict[str, object]) -> Admission:
    """Find the admission facts in one status document.

    Parameters
    ----------
    data : dict[str, object]
        One decoded status document. It is not modified.

    Returns
    -------
    Admission
        The producer's object when present, even if unusable; otherwise the
        counts that the lists support, or ``Unavailable`` when they support
        none. No readiness verdict is ever derived.

    Examples
    --------
    >>> data = {"held": 1, "groups": [{"state": "running"}], "queued": []}
    >>> read_admission(data)
    Derived(running=1, draining=0, server_drain=0, queued=0)
    >>> read_admission({"held": 4, "groups": []})
    Unavailable()
    """
    if "admission" in data:
        return Reported(data["admission"])
    counts = _group_counts(data.get("groups"), data.get("held"))
    waiting = _queue_length(data.get("queued"))
    if not counts and waiting is None:
        return Unavailable()
    return Derived(**counts, queued=waiting)
