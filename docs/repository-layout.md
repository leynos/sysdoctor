# Repository layout

`sysdoctor/` contains the standard-library-only diagnostic package. Its
`[project.scripts]` entries install the `sysdoctor`, `sysdoctor-buildlimits`,
and `sysdoctor-cargo-cache` commands.

## Command entry points

- `cli.py` implements the `sysdoctor` console script and maps an interrupt to
  exit status 130.
- `dashboard.py` owns the dashboard's command line, JSON document, and table.
- `buildlimits_collect.py` owns the `sysdoctor-buildlimits` command line and
  cache lifecycle. `buildlimits_cli.py` lets the dashboard start it with
  `python -m`.
- `cargo_cache.py` is the self-contained `sysdoctor-cargo-cache` sampler.

## Probe boundary

- `command.py` owns every external read and its argument allowlist, including
  `companion_command`, which builds the one accepted companion vector.
- `command_journals.py` holds the fixed journal vectors that `command.py`
  allowlists.
- `procfs.py` reads procfs and cgroup text, and `host.py` reads host and systemd
  state.
- `units.py` renders unit and cgroup rows.

## Dashboard sections

- `rows.py` builds the dashboard rows, including the disk and pressure rows,
  from the dashboard's bounded snapshot and each section's own probes.
- `agents.py`, `claude.py`, and `transcripts.py` count native agent turns from
  lifecycle evidence, and `turns.py` turns that evidence and write recency into
  the pure working, quiet, stale, finished, ended early, and history states.
- `mold.py` samples mold linker activity.
- `journal.py` reads one exported journal record.
- `timers.py`, `timer_journal.py` and `timer_report.py` decide, read and word
  the scratch-sweep and uv-cache-prune timer rows.
- `activity.py` reads log, indexing, and cleanup activity.
- `log_stamps.py` reads the timestamp that leads a log line.
- `lody.py`, `lody_wasm.py`, `lody_worker.py`, `lody_argv.py`,
  `lody_logs.py`, and `lody_archive.py` measure the Lody daemon's memory,
  resolve its worker under the supervisor, and read its logs, including the
  tail of rotated archives.
- `lody_instance.py`, `lody_restart_files.py`, `lody_restart_scan.py`,
  `lody_log_lines.py` and `lody_journal.py` observe the daemon's and worker's
  starts, the day's log events and the journal's OOM evidence; `lody_events.py`,
  `lody_kills.py`, `lody_restarts.py` and `lody_oom.py` hold the events and
  the rules that count and explain restarts, and `lody_report.py` renders the
  row and JSON.

## Companion contracts

- `cargo_snapshot.py` and `cargo_validation.py` run and validate the Cargo cache
  sampler's version-1 snapshot, and `companions.py` renders its lock
  observations.
- `buildlimits_snapshot.py` validates the build-limits companion's snapshot.
  `buildlimits_probe.py` owns its fixed read-only probes,
  `buildlimits_admission.py` reads either admission shape, and `buildlimits.py`
  formats its rows.

## Tests and documentation

`tests/` holds the unit, property, snapshot, behavioural, and process-boundary
tests, plus the repository's automation tests. Behavioural scenarios are in
`tests/features/`, with their steps in `tests/`. The build-limits report
snapshot lives in `tests/__snapshots__/`. `docs/schemas/` holds the Cargo cache
snapshot schema. `scripts/` and `.github/` retain the repository's generated
automation.

Import provenance and validation conventions are recorded in the
[developers' guide](developers-guide.md#source-import).
