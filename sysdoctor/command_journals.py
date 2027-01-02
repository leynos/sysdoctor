"""Hold the fixed owner-journal reads that ``command`` allowlists.

Each vector is complete: nothing in it comes from the host or the caller.
"""

CLEANUP_RECORDS = 60
CLEANUP_JOURNAL = [
    "journalctl",
    "--user",
    "-u",
    "rust-cleanup.service",
    "--no-pager",
    "-n",
    str(CLEANUP_RECORDS),
    "-o",
    "json",
]
# The sweep ends each run with one summary line, which also tells a dry run.
SWEEP_JOURNAL = [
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
]
# Records of one OOM read; a full result may have dropped older ones.
LODY_OOM_RECORDS = 2000
# Indexed fields only: "--grep" reads every message the manager wrote, which
# outlasts a probe on a large journal. The ID is systemd's
# SD_MESSAGE_UNIT_OUT_OF_MEMORY. "Reloading finished" has none, so it is found
# by the function that logs it, an internal name: if a systemd release renames
# it, no line is read and repeated notices read as "cannot tell".
LODY_OOM_JOURNAL = [
    "journalctl",
    "--user",
    # Restarts are counted from local midnight; a kill just before it can
    # still explain the first of them.
    "--since",
    "yesterday",
    "MESSAGE_ID=fe6faa94e7774663a0da52717891d8ef",
    "+",
    "_COMM=systemd",
    "CODE_FUNC=invoke_main_loop",
    "--no-pager",
    "-n",
    str(LODY_OOM_RECORDS),
    "-o",
    "json",
    "--output-fields=MESSAGE,USER_UNIT",
]
# Reads whether this boot has any line from the reload function at all, which
# tells a quiet day from a renamed function.
LODY_RELOAD_CHECK = [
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
]
