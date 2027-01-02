# Migrating from the dev-env-rocky scripts and the generated package

`sysdoctor` was imported from the `dev-env-rocky` repository at revision
`14aeecd4bffa20b1437cc1096ae5b5a256ab8ef4`. There it was shipped by the
`lody_diagnostics` role as three extensionless launchers and twenty-two private
modules, copied flat into the owner's `~/.local/bin` and imported by bare name.
This guide covers both that origin and the generated greeting package that
`main` carried before the import. The project version remains `0.1.0`.

## From the flat scripts

The command names, options, output, JSON documents, and cache locations are
unchanged. Table 1 maps each source file to its target.

| Source file             | Target                                                |
| ----------------------- | ----------------------------------------------------- |
| `sysdoctor`             | `sysdoctor.cli:main` (console script)                 |
| `sysdoctor-buildlimits` | `sysdoctor.buildlimits_collect:main` (console script) |
| `sysdoctor-cargo-cache` | `sysdoctor.cargo_cache` (console script `main`)       |
| `sysdoctor_<name>.py`   | `sysdoctor/<name>.py`                                 |

_Table 1: Source files and their package targets._

What changes:

- Install the package with `uv tool install --python 3.14 .` instead of copying
  files. The commands then live in uv's tool directory rather than in a
  role-managed `~/.local/bin`, and the private modules are no longer copied
  beside them.
- The Python floor is 3.14 rather than the system `/usr/bin/python3`.
- The dashboard starts the two companions as
  `python -P -m sysdoctor.cargo_cache --json` and
  `python -P -m sysdoctor.buildlimits_cli --json --timeout N`, using its own
  interpreter, instead of running a sibling script by path. Scripts that call
  the companion commands directly are unaffected.
- The CodeGraph journal sudoers grant is no longer installed by the same
  repository. Provision it as described in the
  [users' guide](users-guide.md#grant-codegraph-journal-access).

The `lody-session-tree` and `lody-session-report` commands were not part of
this import and remain in `dev-env-rocky`.

## From the generated package

The generated package exported `hello()` and `PACKAGE_NAME`, with an optional
native extension import. All three are removed. The package now installs the
three commands described in the [users' guide](users-guide.md) and exports no
Python API: the modules are an implementation detail of the commands.

## Agent states and dashboard layout

The Claude and Codex agent rows used to report each turn as `active`, `idle`, or
`unknown`. Those labels folded live work, unfinished transcripts, and retained
history together, so a long-running Claude session reported every sub-agent it
had ever started. The rows now name the evidence each count rests on. No
operator action is required. `sysdoctor --json` keeps its keys, but the agent
row text inside `assessments` changes.

| Old label | New label                                                        | Meaning                                                                |
| --------- | ---------------------------------------------------------------- | ---------------------------------------------------------------------- |
| `active`  | `working`                                                        | Unfinished turn, transcript written in the last 10 minutes             |
| `active`  | `quiet ≥10m`                                                     | Unfinished turn with no recent write: a long tool call, or a dead turn |
| `active`  | `stale` (sub-agents)                                             | Unfinished and a day quiet, or (Claude) no newer than its ended parent |
| `idle`    | `idle` (top-level), `finished <24h` (sub-agents)                 | The last reply ended normally                                          |
| `idle`    | `ended early`, `ended early <24h` (sub-agents)                   | API error, `max_tokens`, or an aborted Codex turn                      |
| `idle`    | `history ≥24h` (sub-agents)                                      | Finished or ended, and not written for a day or more                   |
| `unknown` | `unknown`, or `stale` for a child no newer than its ended parent | No readable lifecycle evidence, or (Claude) an abandoned child         |

_Table 2: How the old agent labels map onto the new states._

An ended parent is one that finished or ended early; the comparison is between
the time of its last record and that of the child's.

An API error or `max_tokens` reply used to count as idle. It now counts as
`ended early`, so a rise in that figure points at failing sessions rather than
quiet ones. Example of the new row:

```text
Claude agents  top-level: 57 working, 4 quiet ≥10m, 5 idle, 1 ended early, 24 unknown; sub-agents: 14 working,
               13 quiet ≥10m, 146 stale, 53 finished <24h, 5 ended early <24h, 0 unknown, 723 history ≥24h
```

The layout also changes in two places:

- The four Lody rows now appear together, straight after the host rows. The log
  signal and instance rows used to sit at the bottom, below every build, cache,
  and disk row.
- The `Disk /tmp` row appears only when `/tmp` is a separate filesystem from
  `/`. If a device cannot be identified, the path is still reported.

Update any script, status bar, or alert that matches the old figures in the
agent rows' text, that watched `Disk /tmp` (its absence means the same
filesystem as `/`), or that depends on row order.

## Lody instance row

The `Lody instance` row used to start with `started`, giving only the unit's
start time. It now starts with `daemon started`, followed by the worker's start
and the worker's restarts for the day. `sysdoctor --json` gains a `lody` object
with `daemon_started`, `oom_journal_gap` and `worker`; its other keys are
unchanged. `0 restarts today` appears only after a complete scan of today's
logs that found none. Without a log for today the row says
`restarts today unavailable`, and a partial scan that found none says
`no restart seen today; Lody logs only partly read`; neither gives the day's
count, so do not read them as zero. Update anything that matches the old row
text. See [Lody instance](users-guide.md#lody-instance).

## Timer rows

The dashboard gains the `Scratch sweep` and `uv cache prune` rows after
`Cleanup activity`, and `assessments` in `sysdoctor --json` gains the same two
keys. A host without the timers shows `Not installed`. See
[Scratch sweep and uv cache prune](users-guide.md#scratch-sweep-and-uv-cache-prune).
