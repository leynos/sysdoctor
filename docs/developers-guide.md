# Developer guide

Read the [technical design](design-doc.md) for the architecture and its safety
boundaries, the [repository layout](repository-layout.md) for module
responsibilities, and the [users' guide](users-guide.md) for operation. This
guide explains the contributor workflow.

## Source import

The tool was imported from the private `dev-env-rocky` repository at revision
`14aeecd4bffa20b1437cc1096ae5b5a256ab8ef4`. It originally shipped through that
repository's `lody_diagnostics` role as three extensionless launchers and
twenty-two private modules copied flat into `~/.local/bin`. See the
[migration guide](migration-guide.md) for the mapping from those files to this
package.

The import preserves behaviour. Three changes follow from the new layout and
are the only intended differences:

- Modules import one another as `sysdoctor.<module>` rather than by bare name.
- The dashboard starts its two companions with `python -P -m <module> --json`
  in its own interpreter instead of running a sibling script by path. The
  allowlist in `sysdoctor/command.py` accepts exactly that vector for the two
  modules in `COMPANION_MODULES`; `companion_command` is the one place that
  builds it. `-P` keeps the working directory off the import path, so only the
  installed package can satisfy the module name.
- The launchers became console scripts declared under `[project.scripts]`:
  `sysdoctor` runs `sysdoctor.cli:main`, which maps `KeyboardInterrupt` to exit
  status 130, `sysdoctor-buildlimits` runs
  `sysdoctor.buildlimits_collect:main`, and `sysdoctor-cargo-cache` runs
  `sysdoctor.cargo_cache:main`.

`sysdoctor/buildlimits_cli.py` exists only so that
`python -m sysdoctor.buildlimits_cli` can run the collector. The collector sits
at the 400-line module limit, so it cannot carry its own `__main__` guard.

`sysdoctor/buildlimits_admission.py` reads the admission facts from either
shape of status document. It is pure: `buildlimits.py` and
`buildlimits_probe.py` import it, and it imports neither, so formatting does
not depend on the module that runs subprocesses. `read_admission` returns
`Reported` (the producer's own value, never backfilled), `Derived` (counts, each
`None` when unknown) or `Unavailable`. Derived counts fail closed: a group
list with an unreadable entry or a length other than `held`, or a queue record
without its `request` identifier, leaves the count unknown, never smaller.

`sysdoctor/lody_wasm.py` was split from `sysdoctor/lody.py` for the same
400-line limit. It owns the reading of a process's address-space map:
`read_map` returns a `WasmMap` holding either the WebAssembly memory `sizes`
or, in `unavailable`, why the map could not be read. It is the only entry point
for the map, and `lody.py` and the tests use it.

The runtime uses only the Python standard library. Hypothesis supplies the
property tests and Syrupy preserves the build-limits report snapshot. Tests
remain under top-level `tests/` and import the package, not a directory of
scripts. Python 3.14 syntax is in use, including unparenthesized multi-exception
`except` clauses, which the pinned Ruff formatter produces for a 3.14 target.

## Tests

Tests build synthetic procfs trees, journal replies, and cache directories in
`tmp_path`. None probes the host's service managers, and the sudoers grant is
never exercised. Keep it that way: a test that reads the real `/proc`, journal,
or cache is a defect.

`tests/pinned_journals.py` holds a literal copy of each fixed journal vector,
which the allowlist properties compare against. Change it with any journal
vector in `sysdoctor`.

Use `pytest-bdd` for behaviour that an operator would describe as a scenario,
such as what a command reports for a given host state. Feature files live in
`tests/features/`. A feature's own steps live in its `test_*_behaviour.py`
module; steps that features share live in `tests/steps/`. Unit and property
tests remain plain `pytest` and Hypothesis.

Steps that run the installed `sysdoctor` command live in
`tests/steps/command_steps.py`; its module docstring says how to load them. The
command runs with stubbed host commands and a fixture process table:
`tests/steps/procfs_redirect/sitecustomize.py`, put on `PYTHONPATH`, points
every `pathlib` path under `/proc` at that table, in the command and in the
companions it starts. Nothing in the package exists for this.

- Bound every loop and sample a bounded number of Hypothesis examples. The
  suite is run under a memory cap in constrained environments, for example
  `systemd-run --user --scope -p MemoryMax=6G -p MemorySwapMax=0 make test`.
- `tests/test_sysdoctor_command_properties.py` pins an independent model of the
  probe allowlist. Change the model and the allowlist together, in one commit.
- `tests/test_sysdoctor_cli.py` checks that every declared console script
  resolves, and runs each installed command's `--help` from an unrelated
  directory.

## Turn classification boundary

Design section [6.2](design-doc.md#62-agent-turns) says what the agent rows
mean. The rules live in `sysdoctor/turns.py`, which is pure: no file, clock or
import from `sysdoctor`. Its public names are `turn_state`, `child_state`,
`abandoned_by_parent`, `AGENT_STATES`, `FINISHED_EVIDENCE`,
`AGENT_QUIET_SECONDS` and `AGENT_HISTORY_SECONDS`. An unfinished turn written
within 600 s (`AGENT_QUIET_SECONDS`) is working; a child quiet or ended for
86,400 s (`AGENT_HISTORY_SECONDS`) is stale or history.

The dependencies point one way. `transcripts.py` imports `turns.py`;
`claude.py` imports both; `agents.py` imports all three. Record stamps are
parsed to epoch seconds in `transcripts.py`, so the rules compare instants, not
text.

`now` is injected: `agents.agent_inventory` takes it as an argument and passes
it down, so tests fix the clock and set transcript modification times around it.

`transcripts.py` reads the evidence. `native_record(path, kind)` returns the
newest lifecycle evidence and its record time as a pair. The time is in epoch
seconds, or `None` when the stamp is missing, unreadable or has no offset;
without any evidence the pair is `("unknown", None)`. `quiet_for(path, now)`
returns the seconds since the last write, or `None` if the file cannot be dated.
`observed_turn(path, kind, role, now)` combines the two through `turn_state`.

`claude.py` takes a `Scan(home, now)`: where Claude's data lives and the moment
recency is measured from. `owned_counts(process, scan, counts, workers)` adds
one worker's turns to `counts`, and counts the top-level turn as unknown when
several processes share a working directory. It gets each child's state from
`child_state` and only counts it.

## Dashboard rows

`rows.py` builds the table. `disk_rows(mounts, stat, usage)` takes the mounts
and two probes, which tests replace; `usage` returns anything matching the
`DiskUsage` protocol (`used` and `free` bytes). A mount on the same device as
an earlier one is left out, and one whose device cannot be read is kept.
`pressure_rows()` builds the pressure row. The former `log_rows` builder is
gone: the log signals are one of the `lody_rows`.

`dashboard()` returns the rows and the one Lody observation they present;
`main` turns that into the `lody` object of `--json`. `main` is the composition
root: it supplies a `lody_instance.Sources` of four ports, so a command-level
test can supply its own. `Processes` is the process tree and its clock tick
rate, `Logs` the log directory with the monotonic clock and local day's start,
`journal` a `JournalReader`, and `Counter` the clock and the cgroup's
`oom_kill` reader. `dashboard` takes only the `Counter`, for its samples, and
an observer that `main` composes from the sources. The dashboard reads the
clock at each end of its sample window; the later reading is the observation's
`Moment.now`. `lody_instance.rose_during` decides from the two counter readings
whether the window is evidence of a kill. The result goes into
`DashboardInputs.lody`, which `lody_rows` renders with `lody_report.render`.

## Timer rows

The `Scratch sweep` and `uv cache prune` rows come from four modules, split by
what each may touch:

- `host.py` reads the systemd property strings. `timer_units(units, stem)`
  translates every probed unit's properties, for the name that a `.service` and
  a `.timer` share, into a `timers.Service` and a `timers.Timer`, with `None`
  for a unit that was not returned. It judges nothing and words nothing.
- `timers.py` is pure and imports no adapter. `assess` returns an `Assessment`:
  `UNAVAILABLE` when either unit was not returned; `NOT_INSTALLED` when both
  are not found; `WARNING` with typed reasons, for a unit that is not loaded, a
  timer that is inactive or not enabled, or an unsuccessful service; `RUNNING`;
  `NO_RUN` without an exit time; and `HEALTHY` after a finished run.
  `has_succeeded` says whether a loaded service's finished run succeeded.
  `last_run` picks the summary that carries the service's invocation identifier
  and returns it as a `SweepRun`, or an `Unknown` reason.
- `timer_journal.py` reads the sweep's summaries through a
  `journal.JournalReader` that tests supply, and alone knows the journal's
  field names and the summary's wording. A property test holds its parser to
  the read's own `--grep` filter, in `command_journals.py`.
- `timer_report.py` holds every word of the rows. `timer_rows`, which `rows`
  calls, assesses both timers and, when the sweep's run succeeded, adds its run
  mode.

The values carry the manager's own words beside what they mean, for the report
to print; no rule in `timers.py` reads them. `cleanup_health`, in `host.py`,
predates this split and still judges and words the rust-cleanup row itself.

`journal.py` holds the `JournalReader` type and the one reader of a JSON
journal record, and `units.timestamp` reads a unit's printed time.

## Lody restart reporting

Design section [6.1](design-doc.md#61-lody-memory) says what the row means. The
modules split by what they may touch:

- `lody_events.py` defines the events (`RunnerStarted`, `WorkerSpawned`,
  `WorkerStarted`, `HeapRestartAnnounced`, `RetryPublished`, `FatalPublished`
  and `RestartRequested`) and why a worker went: a `Cause`, an `ExitStatus` or
  an `UnrecognizedExit`.
- `lody_restarts.py` holds the rules over them: `find_restarts`, `read_from`,
  `coverage`, `shown` and `infers_first_worker`. `lody_oom.py` holds
  `attribute`, which names the restarts that the OOM killer caused.
  `lody_kills.py` says which typed journal events (`OomNotice`, `Reload`) count
  for a unit (`classify`), which notices are kills (`needs_reload_check`,
  `weigh_journal`, `notices_no_reload_explains`) and names any `JournalGap`.
  Neither reads a file, a clock or a log format. Test them with typed values
  and explicit times.
- `lody_log_lines.py` is the only module that knows Lody's line forms.
  `read_events` turns log lines into those events. It makes no judgement about
  repeats: `lody_restarts` counts a retry once while the same cause and delay
  are published with no spawn or start between, and a fatal state once while
  its cause does not change.
- `lody_restart_files.py` lists the logs in the directory it is given and
  decodes them as bounded lines. `lody_restart_scan.py` keeps the restart lines
  within byte, line and time caps, on the clock it is given; the time cap
  covers the listing too.
- `lody_journal.py` makes the journal reads through an injected `JournalReader`,
  reads each record with `journal.entry`, and turns it into a typed event; it
  alone knows the message texts.
- `lody_argv.py` says from a process's arguments whether it is the worker. It is
  pure; `lody_worker.py` does the procfs reads and asks it.
- `lody_instance.py` observes, each step taking only the port it reads. Its
  `Sources` holds the ports and its `Moment` the time; tests pass these rather
  than patching the clock or the home directory. `Instance` holds values and
  typed reasons, never the row's words; its only text is what the unit or the
  host reports, such as the unit's printed start, which `units.timestamp` reads.
  `lody_worker.py` gives its reason as a type, which the memory row words
  through `lody_report` too.
- `lody_report.py` words an `Instance` as the row and as JSON, including every
  cause, worker problem, lookup reason and journal gap, and probes nothing.

`activity.journal_output(argv, timeout)` is the shared journal read, used by
the indexing probe and the OOM reads: it returns the records, an empty string
when nothing matched, or `None` when the probe failed.

`tests/features/lody_instance.feature` runs the whole command over fixtures, as
`tests/features/timer_rows.feature` does for the timer rows.

## Static analysis exceptions

Only `sysdoctor/command.py` and `sysdoctor/buildlimits_probe.py` import
`subprocess`. Each validates its complete argument vector before execution and
carries a narrow `# ruff: ignore[...]` directive that says why. Widening an
allowlist is a reviewed change, not an incidental edit. Tests that start a
process carry the same style of annotation.

The owner journal allowlist in `command.py` accepts `LODY_OOM_JOURNAL`,
`LODY_RELOAD_CHECK`, `CLEANUP_JOURNAL` and `SWEEP_JOURNAL` from
`sysdoctor/command_journals.py`. Widening it means changing
`tests/pinned_journals.py` and the allowlist properties in
`tests/test_sysdoctor_command_properties.py` in the same commit.

Ruff ignores `DOC201` and `DOC501` in test modules, because nested fakes and
fixtures carry one-line docstrings and a Returns or Raises section on each
would restate its body.

### Import duplication follow-up

The duplication gate scores the whole checkout with the strict `top = 0`
setting. The source import contains repeated arrangements that guard separate
contracts, plus a few production families copied unchanged, so each reviewed
family is recorded in `tool.duplication_gate.allow` with a reason, the imported
locations, and a link to this section.

Treat these entries as an import baseline, not as permission to add
duplication. An exception recorded after the import is not part of that
baseline: its reason says that it was reviewed as new, as for the exit
assertion that the dashboard command-line tests share. Reduce the baseline in
focused refactors:

- Consolidate the companion snapshot fixtures shared by the cache, write, and
  probe tests, keeping each contract's assertions visible in its test.
- Parameterize the near-identical Lody memory and log-scan scenarios.
- Review the `buildlimits` formatting helpers and the procfs readers in
  `procfs.py` and `lody_worker.py` for a behaviour-preserving shared helper.
- Retain the allowlist model in the command property tests as a deliberate
  second copy.

Run `make lint` and `make test` after each refactor. Do not replace entries
with directory exclusions or a higher threshold.

### Timer test duplication

The entries that name the timer tests are reviewed exceptions of the same kind
as the Lody ones below:

- `test_sysdoctor_timers.py` opens with the same test-library imports as two
  property modules, and their cases share no subject.
- The `host` fixtures of `test_sysdoctor_timer_behaviour.py` and
  `test_sysdoctor_lody_behaviour.py` each stand in for the host behind a whole
  dashboard run. They stub different commands and hold different state.

### Lody restart test duplication

Some entries under `tool.duplication_gate.allow` are not import baseline
entries: they cover the Lody restart tests. Their modules share fixtures and
imports, and one-line arrangements that the gate reads as clones, while their
cases assert different claims. Each entry's `reason` says which. A new entry
needs a reason of the same kind; shared logic belongs in a helper instead.

## Local workflow

The public entrypoint for formatting, linting, typechecking, tests, and
spelling is `make all`. Narrower Make targets may be invoked when investigating
a specific failure, and changes should be reconciled with the aggregate gate
before being considered complete.

`make lint` checks tracked and untracked Python sources discovered by Git,
including sources under hidden action directories. It runs Ruff 0.17.8,
Interrogate for 100% docstring coverage, Pylint, the DF12 Python lint plugin,
Ambrleaks on `tests/`, the strict Skylos gate and Vulture on test helpers, the
shared Nose duplication gate, and workflow/action validation. Pylint's base
sweep runs on PyPy 3.12 when the selected Python baseline is exactly 3.12; for
a newer baseline it runs on CPython at that baseline. The baseline is the
selected `python_version`, with 3.12 as the minimum supported version. The DF12
Python Lints v0.4.0, Ambrleaks, Skylos, Vulture, and duplication tools run as
isolated tools on Python 3.14.

`make interrogate` prints Interrogate's verbose report and fails on any
`MISSED` row. The percentage alone is not enough, because it is rounded to one
decimal place and can pass a lone undocumented definition. `INTERROGATE`,
`INTERROGATE_TARGETS` and `INTERROGATE_FLAGS` override the command, the paths
and the options.

With default Git source discovery, `fmt`, `check-fmt`, `lint-python`, and
`typecheck` stop with a diagnostic before running tools if Git or repository
metadata is unavailable. GNU Make 4.2 or newer captures one Git result and
checks its `.SHELLSTATUS` immediately; the tools share that captured source
list. `help` and `build` do not depend on source discovery; initialize the
generated project with `git init` before its first quality-gate run.

Rust-enabled projects declare only the PyO3 module initializer as a runtime
entrypoint. The native import tests exercise that boundary, and unused sibling
functions remain blocking.

`make typecheck` runs `ty`, pinned at `0.0.56`: unpinned installations broke
repositories when ty 0.0.56 landed. Bump the pin deliberately — update the
version and fix any new diagnostics in the same pull request.

Ruff and `ty` run from isolated tools on Python 3.14; their versions are pinned
to Ruff 0.17.8 and `ty` 0.0.56. `make check-fmt` and `make fmt` also check or
apply Markdown table formatting with mdtablefix 0.6.1.

`make yamllint`, part of `make lint`, checks every tracked YAML file with
`yamllint --strict` (1.38.0). `make lint-actions` validates workflow syntax
with actionlint, composite actions with action-validator, and shell scripts
with shellcheck. `make markdownlint` runs markdownlint-cli2 and the spelling
gate. Spelling uses `typos-config-builder` with scope `all`.

Run `make audit` as the dependency vulnerability gate. It runs `pip-audit` for
Python dependencies, and Rust-enabled projects also run `cargo audit` from the
`rust_extension` crate directory.

## Automation scripts

The [Scripting standards](scripting-standards.md) document provides guidance
for adding or updating helper scripts. New and updated scripts are expected to
use `Cyclopts` for command-line interfaces, `cuprum` for typed and
catalogue-bound external command execution, `pathlib` for filesystem paths, and
`cmd-mox` for tests that mock external executables.

Script changes should update the scripting guide when they introduce a new
convention, command catalogue, testing pattern, or operational expectation that
future contributors need to follow.

## GitHub Actions

The generated repository includes GitHub Actions workflows and local composite
actions under `.github/`.

- `.github/workflows/ci.yml` runs on pushes to `main` and on pull requests. It
  sets up the selected `python_version` baseline (at least 3.12), installs
  `uv`, validates the generated `Makefile` with `mbake`, installs CLI tools,
  then runs `make build`, `make check-fmt`, `make lint`, `make typecheck`,
  `make markdownlint`, and `make audit` except for Dependabot pull requests via
  `if: github.actor != 'dependabot[bot]'`. The Markdown target includes
  repository-wide spelling. CI provisions Rust/Cargo toolchains for installing
  CLI tools, then delegates coverage generation to the shared coverage action.
  Rust lint and test tools are installed and `rust_extension/Cargo.toml` is
  passed to coverage only when the Rust extension is enabled.
- `.github/workflows/audit.yml` runs `make audit` against the default branch
  weekly as the compensating control for the Dependabot CI bypass.
- `.github/workflows/release.yml` publishes wheels when a `v*.*.*` tag is
  pushed. It builds a pure Python wheel, creates a GitHub release with
  generated release notes, downloads wheel artefacts, and uploads them to the
  tag release.
- `.github/workflows/build-wheels.yml` is a reusable workflow for extension
  builds. It accepts a Python version and builds wheels across Linux, Windows,
  and macOS architectures via `.github/actions/build-wheels`.
- `.github/workflows/coverage-main.yml` measures coverage on `main`, advances
  the ratchet baseline that pull requests compare against, and is the only
  workflow that sends coverage to CodeScene.

- `.github/workflows/mutation-testing.yml` runs daily at 09:30 UTC and supports
  manual dispatch. It delegates to reusable workflows from
  `leynos/shared-actions`; stagger the generated cron schedule before adopting
  it alongside other repositories.

  The mutmut job is generated only when the minimum Python version is 3.13 or
  newer because the shared workflow helpers require Python 3.13 or newer.

- `.github/actions/build-wheels` wraps `cibuildwheel` with `uvx` and uploads
  architecture-specific wheel artefacts.
- `.github/actions/pure-python-wheel` builds a pure Python wheel with
  `uv build --wheel` and uploads the resulting artefact.
- `.github/dependabot.yml` enables dependency update pull requests for GitHub
  Actions and Python packages. Rust-enabled projects also receive Cargo updates.

CI installs actionlint and ShellCheck with the shared `install-yaml-lint`
action. It also provisions stable Rust/Cargo for the `mdtablefix`
`cargo-binstall` installer in both pure-Python and Rust-enabled projects. These
prerequisites do not change the selected `python_version` application baseline.
In Rust-enabled projects, the Rust lint and test cache uses the
`rust_extension -> target` workspace while retaining the tool-cache
directories; Rust-specific cache configuration and tools remain conditional on
the extension.

The `CS_ACCESS_TOKEN` secret must be configured when CodeScene coverage upload
is required; without it, `coverage-main.yml` skips the upload. The shared
upload action pins and verifies the CodeScene command-line tool itself.

## Shared spelling configuration

Run `make spelling` to enforce en-GB-oxendict spelling. The shared
`typos-config-builder` gate regenerates `typos.toml` from the live estate
dictionary in `leynos/agent-helper-scripts` and the `typos.local.toml` overlay
on every run, then checks tracked Markdown. A word added to the shared
dictionary therefore needs no change here, and `typos.toml` must never be drift
checked in continuous integration. `typos.toml` is generated output, but it is
tracked: commit the regenerated file after a `make spelling` run changes it.
The local cache that keeps the gate usable when the authority is temporarily
unreachable is ignored by Git. Add only narrow project-specific terms and
exclusions to `typos.local.toml`; never edit generated `typos.toml` by hand.
