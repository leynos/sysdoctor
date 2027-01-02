"""Recognize the Lody worker from a process's arguments.

The worker is the Lody CLI run with ``start``. This module is pure: it judges
an argument list and reads nothing. ``lody_worker`` finds the processes.
"""

import itertools
import re
from pathlib import Path

WORKER_ARGUMENT = "start"
# Where the managed daemon installs each release of the CLI, one directory each.
MANAGED_PAYLOADS = ("daemon-managed", "payloads")
# Lody names each payload's directory by the SHA-256 of what it holds.
PAYLOAD_DIGEST = re.compile(r"[0-9a-f]{64}")


def _is_lody_cli(script: str) -> bool:
    """Recognize the Lody CLI by the path it is run from.

    Returns
    -------
    bool
        Whether the path is the ``lody`` command, the packaged entry point, or
        a payload that the managed daemon installed.
    """
    parts = Path(script).parts
    if parts[-1:] == ("lody",) or parts[-3:] == ("lody", "dist", "index.js"):
        return True
    if parts[-1:] != ("index.js",) or parts[-4:-2] != MANAGED_PAYLOADS:
        return False
    return PAYLOAD_DIGEST.fullmatch(parts[-2]) is not None


def is_worker_argv(argv: list[str]) -> bool:
    """Recognize ``node [flags] <lody> start ...``, the runner's worker launch.

    Parameters
    ----------
    argv : list[str]
        A process's arguments.

    Returns
    -------
    bool
        Whether the Lody CLI is run with ``start``, whatever follows.

    Examples
    --------
    >>> is_worker_argv(["node", "/usr/bin/lody", "start"])
    True
    """
    return any(
        _is_lody_cli(script) and command == WORKER_ARGUMENT
        for script, command in itertools.pairwise(argv)
    )
