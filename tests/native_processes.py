"""Create the synthetic procfs entries that identify native agent workers."""

import typing as typ

if typ.TYPE_CHECKING:
    from pathlib import Path


def add_process(proc: Path, pid: int, name: str, parent: int = 1) -> Path:
    """Create the procfs fields needed to identify a live native worker.

    Parameters
    ----------
    proc : Path
        The synthetic ``/proc``.
    pid : int
        The process identifier.
    name : str
        The process's ``comm``.
    parent : int
        The parent's process identifier.

    Returns
    -------
    Path
        The process's directory.

    Examples
    --------
    ``add_process(tmp_path / "proc", 60, "codex")`` adds one Codex worker.
    """
    path = proc / str(pid)
    (path / "fd").mkdir(parents=True)
    (path / "comm").write_text(name)
    (path / "stat").write_text(f"{pid} ({name}) S {parent} 0 0")
    return path
