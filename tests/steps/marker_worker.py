"""Give a fixture ``/proc`` a worker that marks it as the one being read."""

import typing as typ

if typ.TYPE_CHECKING:
    from pathlib import Path


def add_marker_worker(proc: Path, pid: str = "4242") -> None:
    """Add one idle Codex worker to a fixture ``/proc``.

    Parameters
    ----------
    proc : Path
        The fixture tree.
    pid : str
        The worker's process identifier.

    Examples
    --------
    ``add_marker_worker(tmp_path / "proc")`` makes the Codex row count one.
    """
    worker = proc / pid
    (worker / "fd").mkdir(parents=True)
    (worker / "comm").write_text("codex\n", encoding="utf-8")
    (worker / "stat").write_text(f"{pid} (codex) S 1 0 0\n", encoding="utf-8")
