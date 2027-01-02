"""Point every ``pathlib`` path under ``/proc`` at a fixture tree.

A test puts this directory on ``PYTHONPATH``, so that Python imports it before
the installed command's ``main`` runs, and again in each companion process the
command starts. ``TEST_PROCFS_ROOT`` names the tree. The package reads
``/proc`` only through ``pathlib``, so this covers it without a test option in
the product.
"""

import os
import pathlib
from unittest import mock


def _redirect_procfs(root: str) -> None:
    """Replace the path constructor for the life of the process."""
    construct = pathlib.PurePath.__init__

    class Unredirected(pathlib.PurePosixPath):
        """A path that keeps the constructor the others lose."""

        def __init__(self, *segments: str | os.PathLike[str]) -> None:
            """Build the path as given."""
            construct(self, *segments)

    # Paths derived from these are of the same class, so nothing here recurses.
    proc, fixture = Unredirected("/proc"), Unredirected(root)

    def redirected(path: pathlib.PurePath, *segments: str | os.PathLike[str]) -> None:
        """Build a path, moving a leading ``/proc`` under ``root``."""
        if segments:
            first = Unredirected(segments[0])
            if first.is_relative_to(proc):
                segments = (fixture / first.relative_to(proc), *segments[1:])
        construct(path, *segments)

    mock.patch.object(pathlib.PurePath, "__init__", redirected).start()


_redirect_procfs(os.environ["TEST_PROCFS_ROOT"])
