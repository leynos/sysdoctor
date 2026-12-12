"""Exercise mold link sampling through a synthetic procfs and clock."""

import shutil
import typing as typ

import sysdoctor.mold as mold_api

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path


def _process(proc: Path, stat: str, threads: int = 1) -> None:
    """Create a process from its procfs ``stat`` prefix: PID, (name), state, PPID."""
    pid, rest = stat.split(" ", 1)
    name = rest[1 : rest.index(")")]
    path = proc / pid
    path.mkdir(parents=True)
    (path / "comm").write_text(f"{name}\n")
    (path / "status").write_text(f"Name:\t{name}\nThreads:\t{threads}\n")
    (path / "stat").write_text(f"{stat} 0 0")


def _sample(
    proc: Path,
    window: float,
    changes: cabc.Sequence[cabc.Callable[[], None]] = (),
) -> str:
    """Run a sample on a fake clock, applying one host change per pause.

    Returns
    -------
    str
        The sampler's summary of the synthetic window.
    """
    now = [0.0]
    remaining = list(changes)

    def pause(seconds: float) -> None:
        """Advance the fake clock and apply the next scripted host change."""
        now[0] += seconds
        if remaining:
            remaining.pop(0)()

    return mold_api.mold_sample(window, proc, clock=lambda: now[0], pause=pause)


def test_sample_groups_fork_helpers_and_flags_unstarted_workers(
    tmp_path: Path,
) -> None:
    """Count each fork pair as one link and skip zombies and other programs."""
    proc = tmp_path / "proc"
    _process(proc, "100 (ld.mold) S 50")
    _process(proc, "101 (ld.mold) R 100", 24)  # Forked worker linking.
    _process(proc, "200 (mold) S 60")
    _process(proc, "201 (mold) S 200")  # Worker waiting on MOLD_JOBS.
    _process(proc, "300 (ld.mold) Z 70", 8)
    _process(proc, "400 (bash) S 1")
    assert _sample(proc, 0.4) == (
        "0.4s sample, 3 polls: 2 links seen; concurrent avg 2.0, peak 2; "
        "threads avg 27.0, peak 27 (widest link 25); "
        "1 single-threaded throughout (queued on MOLD_JOBS or starting)"
    ), "fork helpers join their parent's link and zombies are ignored"


def test_sample_catches_a_link_missed_by_the_first_reading(tmp_path: Path) -> None:
    """Report a brief link and average it across the polls without it."""
    proc = tmp_path / "proc"
    _process(proc, "400 (bash) S 1")
    assert _sample(
        proc,
        0.4,
        [
            lambda: _process(proc, "100 (ld.mold) R 50", 8),
            lambda: shutil.rmtree(proc / "100"),
        ],
    ) == (
        "0.4s sample, 3 polls: 1 link seen; concurrent avg 0.3, peak 1; "
        "threads avg 2.7, peak 8 (widest link 8); "
        "0 single-threaded throughout (queued on MOLD_JOBS or starting)"
    ), "a link present for one poll must still be counted"


def test_sample_clears_a_worker_that_gains_threads(tmp_path: Path) -> None:
    """Stop treating a link as queued once its worker starts a thread pool."""
    proc = tmp_path / "proc"
    _process(proc, "100 (ld.mold) S 50")

    def start_pool() -> None:
        """Replace the single-threaded process with its threaded successor."""
        shutil.rmtree(proc / "100")
        _process(proc, "100 (ld.mold) R 50", 12)

    summary = _sample(proc, 0.2, [start_pool])
    assert "0 single-threaded throughout" in summary, (
        "only a link that never gains threads counts as queued"
    )
    assert "peak 12 (widest link 12)" in summary, "the later reading sets the peak"


def test_sample_reports_idle_and_unreadable_process_tables(
    tmp_path: Path,
) -> None:
    """Distinguish an idle host from a process table that cannot be read."""
    proc = tmp_path / "proc"
    _process(proc, "400 (bash) S 1")
    assert _sample(proc, 0.2) == "No mold links in 0.2s sample, 2 polls", (
        "an idle host reports no links rather than an error"
    )
    assert _sample(tmp_path / "missing", 0.2) == (
        "Unavailable: cannot read process table"
    ), "an unreadable process table is reported, not treated as idle"


def test_sample_discloses_partly_unreadable_windows(tmp_path: Path) -> None:
    """Keep readable polls and say how many of them failed."""
    proc = tmp_path / "proc"
    assert _sample(proc, 0.2, [lambda: _process(proc, "400 (bash) S 1")]) == (
        "No mold links in 0.2s sample, 2 polls; 1 of 2 polls unreadable"
    ), "a partial failure must not look like a complete idle window"


def test_sample_reads_at_least_once_and_stops_at_the_deadline(
    tmp_path: Path,
) -> None:
    """Shorten the final pause so that the sample ends on its window."""
    proc = tmp_path / "proc"
    _process(proc, "400 (bash) S 1")
    assert _sample(proc, 0.05) == "No mold links in 0.05s sample, 2 polls", (
        "a window under the poll interval reads at its start and its deadline"
    )
