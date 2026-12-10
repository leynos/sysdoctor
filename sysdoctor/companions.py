"""Read the bundled companion snapshots for the ``sysdoctor`` dashboard.

Both companions are separate installed commands. Their output is validated
before it reaches the dashboard, so malformed or oversized telemetry becomes an
explicit unavailable row rather than a misleading zero.
"""

import math
import typing as typ


def reject_constant(value: str) -> typ.NoReturn:
    """Reject a non-finite JSON constant that strict consumers cannot read.

    Parameters
    ----------
    value : str
        The decoded constant, such as ``NaN`` or ``Infinity``.

    Raises
    ------
    ValueError
        The document carries a constant that strict JSON forbids.
    """
    message = f"Companion JSON carries a non-finite constant: {value}"
    raise ValueError(message)


def finite_float(value: str) -> float:
    """Decode a JSON number only when it is finite.

    Parameters
    ----------
    value : str
        The number as written in the document.

    Returns
    -------
    float
        The decoded finite number.

    Raises
    ------
    ValueError
        The number overflows to infinity.
    """
    number = float(value)
    if not math.isfinite(number):
        message = f"Companion JSON carries an infinite number: {value}"
        raise ValueError(message)
    return number


def cargo_locks(snapshot: dict) -> str:
    """Describe visible queues and sampled spans without claiming latency.

    Parameters
    ----------
    snapshot : dict
        Validated cargo sampler snapshot.

    Returns
    -------
    str
        Human-readable holders, queue depth and observed wait age.
    """
    if snapshot.get("status") == "unavailable":
        return "Unavailable: Cargo cache lock telemetry could not be read"
    descriptions = [_lock_description(lock) for lock in snapshot.get("locks", [])]
    if snapshot.get("state_status") not in {None, "ok"}:
        descriptions.append(f"wait tracking: {snapshot['state_status']}")
    return "; ".join(descriptions) or "Unavailable: no cache lock observations"


def _lock_description(lock: dict) -> str:
    """Describe one lock's holders, queue and observed wait age.

    Parameters
    ----------
    lock : dict
        Validated lock row.

    Returns
    -------
    str
        The lock's rendered observation.
    """
    name = lock.get("name", "unknown")
    status = lock.get("status", "unavailable")
    if status in {"unavailable", "missing"}:
        return f"{name}: {status}"
    shared = lock.get("shared_holders", 0)
    exclusive = lock.get("exclusive_holders", 0)
    queue = lock.get("queue_depth")
    wait = _wait_text(lock.get("oldest_observed_wait_seconds"), queue)
    partial = " (partial visibility)" if status == "partial" else ""
    return (
        f"{name}: {exclusive} exclusive, {shared} shared; "
        f"queue {queue if queue is not None else '?'}; {wait}{partial}"
    )


def _wait_text(oldest: object, queue: object) -> str:
    """Describe the observed wait, or the absence of kernel-listed waiters.

    Parameters
    ----------
    oldest : object
        Sampled observation span in seconds, when one was seen.
    queue : object
        Current queue depth, when visible.

    Returns
    -------
    str
        The sampled span, an explicit unknown, or the no-waiter note.
    """
    if queue == 0:
        return "no kernel-listed waiters"
    if oldest is None:
        return "wait age unknown"
    return f"oldest observed span {oldest:.1f}s"
