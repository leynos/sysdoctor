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

    def redirected(path: pathlib.PurePath, *segments: str | os.PathLike[str]) -> None:
        """Build a path, moving a leading ``/proc`` under ``root``."""
        if segments:
            first = os.fspath(segments[0])
            if first == "/proc" or first.startswith("/proc/"):
                segments = (root + first.removeprefix("/proc"), *segments[1:])
        construct(path, *segments)

    mock.patch.object(pathlib.PurePath, "__init__", redirected).start()


_redirect_procfs(os.environ["TEST_PROCFS_ROOT"])
