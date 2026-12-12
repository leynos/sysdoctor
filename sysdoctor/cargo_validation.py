"""Validate Cargo cache lock rows for the ``sysdoctor`` dashboard.

A lock row is rendered and serialized, so its status, counters and optional
wait age must all be values the dashboard can handle. Anything else is
rejected at the snapshot boundary.
"""

CARGO_LOCK_STATUSES = frozenset({"ok", "partial", "missing", "unavailable"})


def valid_lock_row(row: object, names: set[str]) -> bool:
    """Validate one lock row and consume its name from the expected set.

    Parameters
    ----------
    row : object
        Decoded lock row.
    names : set[str]
        Lock names not yet seen, consumed in place.

    Returns
    -------
    bool
        Whether the row names an expected lock with valid counters.
    """
    if not isinstance(row, dict):
        return False
    name = row.get("name")
    if not isinstance(name, str):
        return False
    if name not in names:
        return False
    status = row.get("status", "unavailable")
    if not isinstance(status, str) or status not in CARGO_LOCK_STATUSES:
        return False
    names.remove(name)
    return valid_lock_counts(row)


def valid_lock_counts(row: object) -> bool:
    """Report whether a lock row's counters and wait age are well formed.

    Parameters
    ----------
    row : object
        Decoded lock row, which may not be an object at all.

    Returns
    -------
    bool
        Whether the row is an object whose counters are non-negative integers
        and whose optional wait age is a non-negative finite number.
    """
    if not isinstance(row, dict):
        return False
    for field in ("exclusive_holders", "shared_holders", "queue_depth"):
        optional = field == "queue_depth"
        if not valid_counter(row.get(field), optional=optional):
            return False
    age = row.get("oldest_observed_wait_seconds")
    if age is None:
        return True
    return valid_wait_age(age)


def valid_counter(number: object, *, optional: bool) -> bool:
    """Report whether a counter is a non-negative integer.

    Parameters
    ----------
    number : object
        Decoded counter value.
    optional : bool
        Whether an absent value is acceptable.

    Returns
    -------
    bool
        Whether the counter is usable.
    """
    if number is None and optional:
        return True
    return type(number) is int and number >= 0


def valid_wait_age(age: object) -> bool:
    """Report whether a sampled wait age can be rendered and serialized.

    Parameters
    ----------
    age : object
        Decoded wait-age value.

    Returns
    -------
    bool
        Whether the value is a finite, non-negative number.
    """
    if isinstance(age, bool) or not isinstance(age, (int, float)):
        return False
    try:
        return 0 <= float(age) < float("inf")
    except OverflowError:
        return False


def valid_locks(locks: list, names: set[str]) -> bool:
    """Report whether every lock row is usable and names an expected lock.

    Parameters
    ----------
    locks : list
        Decoded lock rows.
    names : set[str]
        Lock names still expected, consumed in place.

    Returns
    -------
    bool
        Whether every row names an expected lock with valid counters.
    """
    return all(valid_lock_row(row, names) for row in locks)
