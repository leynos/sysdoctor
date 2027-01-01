"""Share setup between the test modules."""

import re
import typing as typ

import pytest
from native_processes import add_process

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path


@pytest.fixture
def claude_root(tmp_path: Path) -> cabc.Callable[..., Path]:
    """Make live Claude processes, each with its own project directory.

    Returns
    -------
    collections.abc.Callable[..., Path]
        Takes an optional PID and returns the root transcript's path.
    """

    def make(pid: int = 50) -> Path:
        """Add one process and say where its root transcript belongs.

        Returns
        -------
        Path
            The root transcript, not yet written.
        """
        process = add_process(tmp_path / "proc", pid, "claude")
        cwd = tmp_path / f"project-{pid}"
        cwd.mkdir()
        (process / "cwd").symlink_to(cwd)
        slug = re.sub(r"[^a-zA-Z0-9_-]", "-", str(cwd))
        return tmp_path / ".claude/projects" / slug / "root.jsonl"

    return make
