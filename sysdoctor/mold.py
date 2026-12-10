"""Sample mold link concurrency for the ``sysdoctor`` dashboard.

Links are often brief, so the module polls the process table across the
requested window rather than trusting a single reading. Zombies and unrelated
programs never count as links.
"""

import time
import typing as typ
from pathlib import Path

import sysdoctor.procfs as procfs_api

if typ.TYPE_CHECKING:
    import collections.abc as cabc

MOLD_POLL_SECONDS = 0.2


def _mold_processes(entries: list[Path]) -> dict[str, tuple[str, int]]:
    """Snapshot live mold processes, excluding zombies and other programs.

    Returns
    -------
    dict[str, tuple[str, int]]
        Parent PID and thread count keyed by PID.
    """
    processes = {}
    for process in entries:
        if not process.name.isdigit():
            continue
        try:
            if (process / "comm").read_text().strip() not in {"ld.mold", "mold"}:
                continue
            status = procfs_api.fields(procfs_api.read(process / "status"))
            state = (process / "stat").read_text().rsplit(")", 1)[1].split()
        except OSError, IndexError:
            continue
        if state[0] not in {"Z", "X"}:
            processes[process.name] = (state[1], status.get("Threads", 0))
    return processes


def _mold_links(proc_root: Path) -> dict[str, tuple[int, int]] | None:
    """Group live mold processes into links for one poll of the process table.

    Returns
    -------
    dict[str, tuple[int, int]] | None
        Process and thread counts keyed by link root, or None if unreadable.
        mold forks a helper per link by default, so a mold child of a mold
        parent is counted as part of its parent's link.
    """
    try:
        processes = _mold_processes(list(proc_root.iterdir()))
    except OSError:
        return None
    links = {}
    for pid, (parent, threads) in processes.items():
        root = parent if parent in processes else pid
        count, total = links.get(root, (0, 0))
        links[root] = (count + 1, total + threads)
    return links


def _mold_summary(
    window: float, polls: list[dict[str, tuple[int, int]]], unreadable: int
) -> str:
    """Summarize readable polls, counting each poll with no links as zero.

    Returns
    -------
    str
        Links seen, average and peak concurrency, threads and queued links.
    """
    attempts = len(polls) + unreadable
    header = f"{window:g}s sample, {attempts} polls"
    failed = f"; {unreadable} of {attempts} polls unreadable" if unreadable else ""
    narrow = _single_threaded_links(polls)
    if not narrow:
        return f"No mold links in {header}{failed}"
    concurrent = [len(links) for links in polls]
    threads = [sum(total for _, total in links.values()) for links in polls]
    widest = max(total for links in polls for _, total in links.values())
    # A worker with no thread pool is waiting on MOLD_JOBS or has only just
    # started; remaining so across polls makes waiting the likelier reading.
    return (
        f"{header}: {len(narrow)} link{'s' if len(narrow) != 1 else ''} seen; "
        f"concurrent avg {sum(concurrent) / len(polls):.1f}, peak {max(concurrent)}; "
        f"threads avg {sum(threads) / len(polls):.1f}, peak {max(threads)} "
        f"(widest link {widest}); {sum(narrow.values())} single-threaded throughout "
        f"(queued on MOLD_JOBS or starting){failed}"
    )


def _single_threaded_links(
    polls: list[dict[str, tuple[int, int]]],
) -> dict[str, bool]:
    """Identify links that never gained a thread pool across the window.

    Parameters
    ----------
    polls : list[dict[str, tuple[int, int]]]
        One process-link snapshot per poll.

    Returns
    -------
    dict[str, bool]
        Whether each link stayed single-threaded for every poll it appeared in.
    """
    narrow: dict[str, bool] = {}
    for links in polls:
        for root, (count, total) in links.items():
            narrow[root] = narrow.get(root, True) and total <= count
    return narrow


def mold_sample(
    window: float,
    proc_root: Path = Path("/proc"),
    *,
    clock: cabc.Callable[[], float] = time.monotonic,
    pause: cabc.Callable[[float], None] = time.sleep,
) -> str:
    """Poll mold links across a window, because links are often brief.

    Parameters
    ----------
    window : float
        Seconds to sample. The process table is always read at least once.
    proc_root : Path
        Process table, injectable for hermetic tests.
    clock : Callable[[], float]
        Monotonic time source, injectable for hermetic tests.
    pause : Callable[[float], None]
        Delay between polls, injectable for hermetic tests.

    Returns
    -------
    str
        A summary of the window, including links no single reading would catch.
    """
    deadline = clock() + window
    polls = []
    unreadable = 0
    while True:
        links = _mold_links(proc_root)
        if links is None:
            unreadable += 1
        else:
            polls.append(links)
        remaining = deadline - clock()
        if remaining <= 0:
            break
        pause(min(MOLD_POLL_SECONDS, remaining))
    if not polls:
        return "Unavailable: cannot read process table"
    return _mold_summary(window, polls, unreadable)
