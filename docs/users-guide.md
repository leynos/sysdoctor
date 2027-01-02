# sysdoctor users' guide

`sysdoctor` is a read-only health dashboard for Linux build and agent hosts. It
reports host resources, user and system service state, compile admission, Cargo
package-cache lock queues, agent activity, and cleanup scheduling in one table
or one JSON document. It never changes a service, takes a lock, or starts a
build.

The package installs three commands:

- `sysdoctor` renders the dashboard.
- `sysdoctor-cargo-cache` samples Cargo's package-cache locks.
- `sysdoctor-buildlimits` reads build-limits status and a bounded journal
  summary.

The dashboard runs the other two commands itself. Run them directly only to
inspect their raw output.

## Install from a checkout

The tool requires Linux and Python 3.14 or newer. It uses only the Python
standard library at runtime. With [uv](https://docs.astral.sh/uv/) installed,
run this from a checkout:

```bash
uv tool install --python 3.14 .
```

uv places the three commands in its tool directory, normally `~/.local/bin`.
Confirm that the directory is on `PATH`:

```bash
command -v sysdoctor sysdoctor-cargo-cache sysdoctor-buildlimits
```

To use a virtual environment instead, run `uv sync` and invoke the commands with
`uv run`, for example `uv run sysdoctor`.

Run the commands as the user whose sessions and user services are being
inspected. Each probe that needs a missing capability reports unavailable data
instead of failing the whole dashboard.

## Run the dashboard

Print one snapshot:

```bash
sysdoctor
```

Refresh it every five seconds. The Cargo cache row needs repeated samples to
track waiters, so `watch` also maintains that evidence:

```bash
watch -n 5 sysdoctor
```

Emit structured output for scripts:

```bash
sysdoctor --json
```

Table 1 lists the options.

| Option         | Default        | Range                 | Meaning                                      |
| -------------- | -------------- | --------------------- | -------------------------------------------- |
| `--sample`     | 3 seconds      | 0.05 to 10 seconds    | CPU, swap, and mold linker sampling window.  |
| `--timeout`    | 3 seconds      | above 0 to 30 seconds | Per-command timeout for each external probe. |
| `--log-window` | 5 minutes      | above 0 to 60 minutes | Window for Lody log signals.                 |
| `--width`      | terminal width | at least 40 columns   | Table width.                                 |
| `--json`       | off            | not applicable        | Print one JSON document instead of a table.  |

_Table 1: `sysdoctor` options._

An out-of-range value is rejected with a usage error and exit status 2.
Pressing Ctrl-C ends the command quietly with exit status 130. A completed run
exits with status 0 even when individual rows are unavailable, so read the rows
rather than the exit status to judge host health.

## Read the dashboard

Each row has an area and an assessment. A row that cannot be established says
so, usually with `Unavailable:` and a reason. It never reports a missing value
as zero or an empty queue. Table 2 groups the rows.

| Area             | Rows                                                                                                         |
| ---------------- | ------------------------------------------------------------------------------------------------------------ |
| Host resources   | Host memory, Swap, CPU, Disk `/`, Disk `/tmp` (only when separate), Pressure metrics.                        |
| Lody daemon      | Lody, Lody memory, Lody log signals, Lody instance.                                                          |
| CodeGraph engine | CodeGraph, CodeGraph activity.                                                                               |
| Agents           | Claude agents, Codex agents.                                                                                 |
| Build limits     | Compile admission, Compiler descriptors, Compile cache, Compile latency, Compile outcomes, Compile pressure. |
| Build tooling    | sccache, Compiler memory, Mold linker, Cargo cache.                                                          |
| Cleanup          | Rust cleanup, Cleanup activity, Scratch sweep, uv cache prune.                                               |

_Table 2: Dashboard rows by area._

The four Lody daemon rows appear together, straight after the host memory,
swap, and CPU rows. Free space is shown once per filesystem: `Disk /tmp`
appears only when `/tmp` is a separate filesystem from `/`, because on a shared
filesystem it would repeat the same figures. If a device cannot be identified,
the path is still reported. Pressure metrics close the table.

### Services

The Lody daemon, build-limits units, sccache, and the Rust cleanup, scratch
sweep and uv cache prune services and timers are queried through the owner's
user systemd manager. The CodeGraph engine is queried through the system
manager. A failed probe of either manager leaves the results from the other
intact.

### Scratch sweep and uv cache prune

Each row reports one user timer and its service: `stale-scratch-sweep` and
`uv-cache-prune`. It gives the timer's state, the last run's result, exit
status and finish time, and the last trigger, and starts with `WARNING` when
the run failed, the timer is not active, or the timer is not enabled
permanently (a timer enabled only until reboot counts). While the service is
running, the row gives the run's start time in place of the result, exit status
and finish time. `Not installed` means that the host has neither unit.
`No run since the user manager started` means that systemd holds no result to
report, for example after a reboot.

The scratch sweep removes nothing when it runs with `--dry-run`. The row then
ends with `dry run:` and what the sweep would have removed, read from the run's
own summary line in the user journal. Only a line that the journal records
against that run's invocation identifier counts. `run mode unknown` means that
no such line, or the identifier, could be read, so the run may have been a dry
run.

### Build limits

The build-limits rows separate supervisor health, admission readiness, cache
state, and recent metrics. A healthy but saturated pool can be ready while
requests queue. Cached metrics can be stale or unavailable independently of
live status.

Since commit `71146489`, `buildlimits` reports an `admission` object, with the
readiness state, its reason, and the running, draining, server-drain and queued
counts. `buildlimits` has published no release to map that commit to, and its
version number does not tell the two shapes apart, so the commit is the
boundary; any later release will contain the object. Supervisors installed from
earlier source report only lists of held groups and waiting requests. For
those, the Compile admission row counts the lists from the same status reply
and shows readiness, state and reason as unavailable: neither a healthy
supervisor nor a full pool shows that admission can make progress. A count shows
`n/a` when its list is missing or holds an entry that cannot be interpreted,
and the group counts also show `n/a` when the number of listed groups differs
from the slots held. When `admission` is present, the lists are never used in
its place.

### Agents

The Claude and Codex rows count top-level and sub-agent turns across the
current user's live native runtimes, from transcript metadata and write times
only. Nothing in these rows proves that a process is executing, so each state
names its evidence:

- **working:** the turn is unfinished and its transcript was written in the
  last 10 minutes.
- **quiet ≥10m:** the turn is unfinished but its transcript has not been
  written for 10 minutes. A long tool call, an interrupted turn, and a dead
  turn all look like this.
- **stale** (sub-agents only): the turn is unfinished and the child has been
  quiet for a day. A Claude child is also stale when its parent finished or
  ended early no earlier than the child's last record; Codex children are not
  compared with a parent.
- **idle** (top-level) or **finished <24h** (sub-agents): the last reply ended
  normally.
- **ended early:** the last reply was an API error or hit `max_tokens`, or a
  Codex turn was aborted. These are not counted as idle or finished.
- **history ≥24h** (sub-agents only): a child that finished or ended early and
  whose transcript was last written a day or more ago. Claude counts every
  child transcript of a live session, and a long-running session retains
  hundreds of them, so history is shown apart from current activity.
- **unknown:** no readable lifecycle evidence, or no write time where the
  state depends on one.

`sysdoctor --json` carries no structured agent counts; the row text appears
only in `assessments`.

- Codex children are counted from live workers' open native rollouts, because
  several agents can share one process.
- Claude uses the latest project transcript only when exactly one live Claude
  process owns that working directory.
- Other processes' arguments and conversation text are never printed.
- Lifecycle lookup reads at most 32 MiB backwards from the end of each file, so
  an unavailable lifecycle marker stays unknown.

### Mold linker

The mold row polls `ld.mold` links for all users across the `--sample` window,
sharing that window with the CPU and swap rows. It treats each link's forked
`ld.mold` helper as part of that link, and reports the links seen, average and
peak concurrency, and threads. A link whose worker stays single-threaded
throughout is probably waiting on the `MOLD_JOBS` lock, although a link seen
only briefly may have just started.

### Lody memory

The Lody memory row starts with the daemon's current WebAssembly memory size,
measured from its address-space map. The largest allocation is the heap, which
can grow to 4096 MiB and never shrinks, so only a restart reclaims it. The rest
of the row comes from the daemon's `[event-loop]` journal lines or, when the
unit runs Lody's supervisor, from the worker's lines in `~/.lody/logs`,
including the newest part of rotated `.log.gz` archives.

Lody writes these lines only when its event loop lags, so check the reading's
age: there may be none soon after a restart. The row warns once the heap has
reached 3584 MiB. If the map shows no WebAssembly memory, the warning uses the
non-ArrayBuffer external figure (`external` minus `arrayBuffers`), which reads
slightly higher.

The row also uses that figure when the map cannot be read, and then says so as
`WASM map unavailable`, with the reason: `not found` (there was no map at the
process's path, which does not by itself show that the process has exited),
`permission denied` or `read failed`. A failed read is not a measurement of
zero, and the `[event-loop]` readings and their warning are unaffected. In a
row that measured a process, the absence of both that wording and a `WASM heap`
figure means that the map was read and showed no recognized reservation. A row
that measured no process says nothing about the map: for example
`Unavailable: Lody is not running`, or a supervisor whose worker cannot be
resolved.

The row measures the worker, not the supervisor, and names both process
identifiers. It says so when the worker is missing, ambiguous, or cannot be
dated. A log that cannot be read is reported as unavailable or partial, never
as a quiet worker. A scan that discarded older content to stay within its 8 MiB
per-log budget says so instead of claiming that the worker has logged nothing.

### Lody instance

The row gives the daemon's start, as the unit reports it, and the worker's.
Under `lody daemon-runner` the worker can restart many times without the unit
restarting, so the row also counts the restarts since local midnight and lists
the latest three, each with its time and cause:

```text
daemon started Sun 2026-12-06 22:00:01 CET; worker started Mon 2026-12-07 17:47:21 CET
(2 restarts today: 17:18 OOM kill, 17:47 OOM kill); limit events are cumulative for the current cgroup,
not rates
```

`worker started with the daemon` is used only when the daemon started today,
the worker started within a minute of it, and a complete scan of today's logs
shows no restart since. It is an inference from those times and from Lody's
logs: the tool does not trace the process's lineage. Otherwise the row gives
the worker's start time. `0 restarts today` follows a complete scan that found
none. `worker not running` means that no worker exists: the unit is not active,
or its runner has none because it is between restarts or has given up.
`worker unknown` gives the reason why no process could be named, for example
two candidates.

Every worker start after the daemon's first counts as a restart, once, whether
or not a crash or a request explains it. A restart is dated by the crash; a
crash whose replacement has not started yet already counts. The same holds for
a remote restart, so a crash of its replacement is a second restart. The runner
may log one retry several times, and it counts once. When an exit reaches the
runner's failure limit, the runner logs `Fatal:` instead of a retry; that exit
counts too, once however often the line is repeated. The line forms are those
of Lody 0.122.0.

A cause is one of:

- `OOM kill`: a crash logged from 2 seconds before to 10 seconds after the
  service manager's OOM-killer message for the unit, or in the same margin
  around a sample window in which the cgroup's `oom_kill` counter rose;
- `heap budget`: a restart that the worker announced to reclaim its
  WebAssembly heap;
- `OOM kill during heap restart`: such a restart with OOM evidence at its exit;
- `remote restart`: the worker asked the supervisor to replace it, which also
  names a request accepted while the worker drained for a heap restart;
- `V8 heap exhausted`: the supervisor found the worker out of JavaScript heap;
- `unknown`: a new worker started and no line says why;
- `exit code N` or `signal`: what the runner reported, when nothing shows an
  OOM kill.

The attribution rests on timing. An OOM kill of another process in the unit
just before an unrelated crash would be read as its cause.
`OOM journal unavailable` means that the journal could not be read, so a crash
shown with its exit may have been a kill, and `OOM journal incomplete` that the
read returned as many records as it may, so older messages may be missing.
`OOM journal cannot tell: no reload record` means that there were several OOM
messages and no reload line anywhere in this boot's journal, and
`cannot tell: reload check failed` that the boot could not be read to find out.
systemd writes those lines only for a daemon-reload, so a host that has not
reloaded since it booted reads `cannot tell` for repeated messages, even when
they are real kills. The lines are found by the name of a function inside
systemd, which is not a public interface, so a release that renames it has the
same effect. `cannot tell` appears only for repeated messages. After such a
rename, a single message that repeats an older kill can read as a new one. The
manager repeats its OOM message after every daemon-reload, so a message within
a second after a reload is ignored, as is a real kill in that second. Restarts
come from `~/.lody/logs`: every log written today is read in full, however
large, up to 256 MiB, 10 seconds, 50,000 restart lines and 10,000 entries in
the directory. The 10 seconds include listing it; if they pass before any log
is read, the restarts are unavailable. `at least` means that a log could not be
read or that one of those limits was reached; the times listed are then the
latest of those seen, and newer restarts may be missing. A lower bound is
certain: when the logs were only partly read, neither a crash nor a worker
start is counted until an earlier line of today, other than a spawn line, has
been read, because the runner may repeat a crash report long after the crash. A
remote restart request still counts. A start that no line explains also needs
an earlier worker of the present daemon to have been seen, since an unread log
may show that the daemon itself had just begun. Each restart listed then is a
real one, though an unread line may have given it an earlier time or another
cause. The price is that the day's first crash is then not counted if nothing
earlier from today was read, even at noon. The row says that the logs were only
partly read, for example `no restart seen today; Lody logs only partly read`.
One case is accepted even when every log was read. Only logs written since an
hour before midnight are read. If the worker crashed before then, its log may
since have been rotated. The runner may then publish that crash again after
midnight, with no replacement in between, for example because the machine
slept. The restart is listed today, at the time of that line. The replacement
follows that line; only the crash is older. `restarts today unavailable` means
that no log written today could be read, for example because the log directory
is missing or nothing has been written since midnight.

In `--json`, `lody.daemon_started` is the daemon start that the row shows. It
and `lody.worker.started` are ISO 8601 times. `lody.oom_journal_gap` is `null`
when the OOM journal's evidence was whole or was not needed, and otherwise the
text that follows `OOM journal` in the row. `lody.worker.pid` is a process
identifier, and `lody.worker.restarts` is a list of `{"at": ..., "cause": ...}`
objects for the current local day. Unobserved values are `null`: a `null` list
means that the logs could not be read, not that there were no restarts.
`lody.worker.restarts_complete` is `false` when the list may be missing entries.

### CodeGraph activity

CodeGraph resources and indexing activity come from the dedicated system service
`codegraph-engine.service` and its system journal. The activity row samples
the last 30 records from the previous five minutes. A quiet tail does not prove
that every worktree has been indexed: workspaces register when managed clients
connect, and embeddings can continue building after structural indexing has
finished.

The probe runs non-interactive `sudo` against `journalctl`. It reports
unavailable activity, rather than a quiet engine, when the permission is absent
or rejected. See
[Grant CodeGraph journal access](#grant-codegraph-journal-access).

## JSON output

`sysdoctor --json` prints one document with five top-level fields.

- `timestamp` is the local collection time as an ISO 8601 string with a UTC
  offset.
- `assessments` maps each row's area to its rendered text, in display order.
- `cargo_cache` is the version-1 snapshot described under
  [Cargo cache locks](#cargo-cache-locks).
- `buildlimits` is the version-1 build-limits snapshot described under
  [Build-limits snapshot](#build-limits-snapshot).
- `lody` carries the facts behind the `Lody instance` row, described under
  [Lody instance](#lody-instance).

If a companion fails, times out, or prints a document that does not match its
contract, the corresponding field holds an explicit unavailable envelope rather
than a partial result. The rest of the dashboard still renders.

## Cargo cache locks

`sysdoctor-cargo-cache --json` reports Cargo's two package-cache locks:
`.package-cache` and `.package-cache-mutate`. For each lock it reports granted
shared and exclusive holders, the kernel-listed queue depth, and the oldest
observed wait span. The dashboard displays these in its Cargo cache row and
includes the snapshot as `cargo_cache` in `--json` output.

The sampler locates locks by device and inode in `/proc/locks`, never by file
name alone. It resolves Cargo's home from `CARGO_HOME`, falling back to
`~/.cargo`. The snapshot follows the
[version-1 schema](schemas/cargo-cache-snapshot-v1.schema.json). Table 3 lists
the top-level fields.

| Field                  | Meaning                                                                              |
| ---------------------- | ------------------------------------------------------------------------------------ |
| `version`              | Always `1`.                                                                          |
| `status`               | `ok`, `partial`, or `unavailable` for the whole sample.                              |
| `state_status`         | `ok`, `reset`, `contended`, or `unavailable` for the wait-tracking state.            |
| `sampled_at_monotonic` | Monotonic clock reading for this sample, in seconds.                                 |
| `duration_kind`        | Always `sampled_wait_span`: spans are observations, not acquisition latencies.       |
| `locks`                | Exactly two entries, each with holders, queue depth, waiter counts, and wait status. |

_Table 3: Cargo cache snapshot fields._

Read the wait figures with these limits in mind:

- A first sample starts every span at zero.
- Reboots, process identity changes, and gaps over 60 seconds reset
  continuity.
- Acquisitions between samples may be missed, so an observed span is not an
  exact or guaranteed minimum duration for a single wait.
- Process age is never reported as lock-wait age.
- Missing or inaccessible observations stay unknown, and a `null` count is never
  an empty queue.
- Compatible shared holders alone do not indicate a queue.

The sampler does not acquire Cargo locks or alter builds. It lists at most 32
holder process identifiers per lock and never prints command lines or
environments.

## Build-limits snapshot

`sysdoctor-buildlimits --json` reads live build-limits status on every
invocation and a bounded summary of the build-limits journal. `--timeout` sets
the per-probe timeout, defaulting to 3 seconds with a maximum of 30. Without
`--json`, it prints one `Area: assessment` line per row.

The snapshot has four top-level fields: `version` (always `1`), `live`,
`metrics`, and `assessments`. `live` holds the status, exit code, decoded data,
and error token of the status probe. `metrics` holds the status, collection
time, age in seconds, error token, and summarized report of the journal query.
`assessments` holds the six rows that `sysdoctor` displays: Compile admission,
Compiler descriptors, Compile cache, Compile latency, Compile outcomes, and
Compile pressure.

The journal query uses a fixed 15-minute window and caps its input at 10,000
records. Truncation is explicit, because aggregates may omit older records.
Missing values stay unknown, and absent optional pressure data means that there
were no pressure observations. Lifetime high-water marks and drain counters
describe observed cumulative snapshots, not changes inside the 15-minute
window. Adapter metrics are self-reported, and direct-fallback counts are not
cache-hit rates.

## State and cache files

Both companions keep disposable private state below
`$XDG_CACHE_HOME/sysdoctor/`. When the variable is unset or relative, they use
`~/.cache/sysdoctor/` instead.

- `cargo-cache.json` records waiter identities between samples. It is bounded
  to 1 MiB and 4,096 identities, in a directory with mode `0700` and a file
  with mode `0600`.
- `buildlimits-metrics.json` caches the summarized journal report for up to 60
  seconds. Retries after a failed query are throttled to once per minute.

The lock and attempt marker must be secured before a journal query starts. If
cache storage is unavailable, the query is skipped. Failed queries or failed
result writes leave prior data explicitly stale or unconfirmed, with its age
when known, or unavailable. Corrupt or oversized state is discarded and
reported as `reset`. Removing the directory loses only continuity evidence, so
it is always safe to delete.

## Grant CodeGraph journal access

The CodeGraph activity row reads the engine's system journal with
`sudo -n -- /usr/bin/journalctl`. The command is fixed:

```plaintext
/usr/bin/journalctl --system -u codegraph-engine.service --since -5min --no-pager -n 30 -o json
```

Grant only that command, for the user who runs `sysdoctor`, in a root-owned
sudoers drop-in with mode `0440`, validated with `visudo -cf` before
installation. A grant of the following shape, with `example` standing for that
user, matches the argument vector exactly and uses no wildcard:

```plaintext
example ALL=(root) NOPASSWD: NOSETENV: /usr/bin/journalctl --system \
    -u codegraph-engine.service --since -5min --no-pager -n 30 -o json
```

sudoers reads the trailing backslash as a line continuation.

The grant gives neither general journal access nor service control. Remove it
if the dashboard no longer needs to read the engine's journal. The package does
not install it: provision it with the host's configuration management.

## Limits

- Every external read passes through one allowlist that accepts only fixed
  `systemctl show`, `journalctl`, `sudo` journal, and companion vectors. A
  widened or malformed vector reports an unavailable probe without starting a
  process.
- Probe output is buffered in memory, and each probe is bounded by `--timeout`.
- Counters such as limit events belong to the current service instance and are
  cumulative, not rates.
- History age includes local agent transcript activity rather than heartbeat
  updates.
- Linux process, cgroup, user systemd, and optional build-limits probes report
  unavailable data when a capability is missing.

## Command reference

Use each command's `--help` for the full option list.

| Command                                              | Exit status 0           | Exit status 2                                 |
| ---------------------------------------------------- | ----------------------- | --------------------------------------------- |
| `sysdoctor [options]`                                | A snapshot was printed. | A usage error.                                |
| `sysdoctor-cargo-cache [--json]`                     | A snapshot was printed. | A usage error.                                |
| `sysdoctor-buildlimits [--json] [--timeout SECONDS]` | A snapshot was printed. | A usage error or a timeout outside its range. |

_Table 4: Command exit statuses._

`sysdoctor` returns 130 when interrupted.
