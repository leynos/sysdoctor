"""Recognize the Lody worker from its arguments alone, with no process tree."""

import pytest

import sysdoctor.lody_argv as argv_api

PACKAGED = "/home/o/lib/node_modules/lody/dist/index.js"
DIGEST = "0f" * 32
MANAGED = f"daemon-managed/payloads/{DIGEST}/index.js"
PAYLOAD = f"/home/o/.lody/{MANAGED}"


@pytest.mark.parametrize(
    "case",
    [
        (["node", "/usr/bin/lody", "start"], True),
        (["node", "--flag", PACKAGED, "start", "--quiet"], True),
        (["node", PAYLOAD, "start"], True),
        (["node", f"/home/o/.lody-oss/{MANAGED}", "start"], True),
        (["node", f"/srv/lody-data/{MANAGED}", "start"], True),
        (["node", f"/srv/daemon-managed/{DIGEST}/index.js", "start"], False),
        (
            ["node", f"/srv/daemon-managed/payloads/{DIGEST}/dist/index.js", "start"],
            False,
        ),
        (["node", f"/srv/payloads/{DIGEST}/index.js", "start"], False),
        (["node", "/srv/daemon-managed/payloads/0f0f/index.js", "start"], False),
        (
            ["node", f"/srv/daemon-managed/payloads/{'0F' * 32}/index.js", "start"],
            False,
        ),
        (["node", f"/srv/daemon-managed/payloads/{DIGEST}0/index.js", "start"], False),
        (["node", "/srv/other/index.js", "start", PAYLOAD], False),
        (["node", PACKAGED, "daemon-runner"], False),
        (["node", PACKAGED, "--start"], False),
        (["node", "/srv/other/index.js", "start"], False),
        (["node", "/srv/tool.js", "start"], False),
        (["node", PACKAGED], False),
        (["start", PACKAGED], False),
        ([], False),
    ],
    ids=[
        "command",
        "packaged-with-flags",
        "managed-payload",
        "open-source-profile",
        "data-directory-override",
        "no-payloads-directory",
        "one-directory-too-deep",
        "not-under-daemon-managed",
        "short-digest",
        "upper-case-digest",
        "long-digest",
        "only-a-later-argument",
        "the-runner",
        "another-argument",
        "another-index",
        "another-script",
        "no-command",
        "start-before-the-script",
        "empty",
    ],
)
def test_a_worker_is_the_lody_cli_run_with_start(
    case: tuple[list[str], bool],
) -> None:
    """The script is known by its path and must be followed by ``start``."""
    argv, is_worker = case
    assert argv_api.is_worker_argv(argv) is is_worker, argv
