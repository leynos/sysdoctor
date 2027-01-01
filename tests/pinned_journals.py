"""Pin the fixed journal reads apart from the module that issues them.

The allowlist properties compare against these literals, so a change to a
journal vector in ``sysdoctor`` has to be made here too.
"""

CLEANUP_JOURNAL = (
    "journalctl",
    "--user",
    "-u",
    "rust-cleanup.service",
    "--no-pager",
    "-n",
    "60",
    "-o",
    "json",
)
OOM_JOURNAL = (
    "journalctl",
    "--user",
    "--since",
    "yesterday",
    "MESSAGE_ID=fe6faa94e7774663a0da52717891d8ef",
    "+",
    "_COMM=systemd",
    "CODE_FUNC=invoke_main_loop",
    "--no-pager",
    "-n",
    "2000",
    "-o",
    "json",
    "--output-fields=MESSAGE,USER_UNIT",
)
RELOAD_CHECK = (
    "journalctl",
    "--user",
    "--boot",
    "_COMM=systemd",
    "CODE_FUNC=invoke_main_loop",
    "--no-pager",
    "-n",
    "1",
    "-o",
    "json",
    "--output-fields=MESSAGE",
)
SWEEP_JOURNAL = (
    "journalctl",
    "--user",
    "-u",
    "stale-scratch-sweep.service",
    "--grep",
    "^(would remove|removed) [0-9]+ directories, about ",
    "--no-pager",
    "-n",
    "20",
    "-o",
    "json",
    "--output-fields=MESSAGE,_SYSTEMD_INVOCATION_ID",
)
