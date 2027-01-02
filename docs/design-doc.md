# sysdoctor technical design

- **Status:** Implemented design, imported from `dev-env-rocky`.
- **Audience:** Maintainers, reviewers, and Linux operators.
- **Implementation baseline:** Source imported from `dev-env-rocky` at revision
  `14aeecd4bffa20b1437cc1096ae5b5a256ab8ef4`; Python 3.14 or newer.
- **Scope:** The `sysdoctor` dashboard and its two companion samplers,
  `sysdoctor-cargo-cache` and `sysdoctor-buildlimits`.
- **Companion documents:** See [documentation contents](contents.md).

## 1. Problem and scope

Build and agent hosts fail in ways that no single tool shows. Compiler
admission can be healthy while a Cargo command waits for the package-cache
lock. An agent daemon can hold a heap that never shrinks. A sampled journal can
be quiet because nothing happened, or because the reader lacked permission.
`sysdoctor` puts these signals in one read-only table and, crucially, keeps
those cases apart.

The tool is a synchronous, single-invocation Python command that uses only the
standard library. It observes: it never restarts a service, takes a Cargo lock,
kills a process, or runs a build. It is designed to be run repeatedly, for
example under `watch`, by the user whose services it inspects.

## 2. Principles

1. **Unknown is not zero.** A value that cannot be established is reported as
   unavailable, partial, or unknown, never as an empty queue or a healthy
   service. Missing permission, a failed probe, and a quiet system are
   different rows of text.
2. **Every read is bounded.** Probes carry a timeout, files are read to a fixed
   limit, scans stop at a fixed count, and the output of a failed bound says so.
3. **One boundary for external reads.** Anything that starts a process passes a
   single allowlist that matches the complete argument vector.
4. **Failure is local.** A failing probe makes its own row unavailable and
   leaves every other row intact.
5. **Disposable state only.** The only state is a private cache that may be
   deleted at any time without losing more than continuity evidence.

## 3. Architecture

Figure 1 shows how one dashboard run is assembled.

```mermaid
flowchart LR
    CLI[sysdoctor.cli] --> DASH[dashboard]
    DASH --> ROWS[rows]
    DASH --> CS[cargo_snapshot]
    DASH --> BS[buildlimits_snapshot]
    ROWS --> HOST[host, units, procfs]
    ROWS --> LODY[lody, activity, agents, mold]
    HOST --> CMD[command allowlist]
    LODY --> CMD
    CS --> CMD
    BS --> CMD
    CMD -->|python -P -m| CC[cargo_cache]
    CMD -->|python -P -m| BL[buildlimits_cli]
    CMD -->|systemctl, journalctl, sudo| OS[(host)]
```

_Figure 1: Dashboard assembly and the probe boundary._

`dashboard.main` gathers a `cargo_cache` snapshot and a `buildlimits` snapshot,
then asks `rows` to build every section. Rows share what the dashboard gathered
once: unit properties, CPU and paging samples, the mold result and the two
snapshots. A section that needs more reads it itself, through the bounded probe
modules (procfs, cgroups, journals and the agent inventory) or, for disks,
through injectable `stat` and `usage` calls.

### 3.1. Probe boundary

`command.run_probe` validates the complete argument vector before anything is
executed and returns `(-1, "", False)` for a rejected vector. The allowlist
accepts these shapes only:

- `systemctl [--user] show UNIT... --property=<fixed list>` for the eleven fixed
  units.
- `journalctl --user` for the Lody event-loop read, with a digits-only,
  non-zero `_PID=` selector, and for the Rust cleanup service's last 60 records.
- The scratch sweep's last 20 summary lines. A summary counts only when its
  `_SYSTEMD_INVOCATION_ID` equals the service's `InvocationID`, which the unit
  read returns: times cannot tell two runs apart, because a run's start is
  given in whole seconds. A user service's output carries that field, and the
  manager keeps the identifier after a oneshot has finished (seen in systemd
  258). Without either, the run mode is unknown.

  A oneshot's `Result=success` alone is not a run result. A user manager that
  has restarted, after a reboot for instance, reports it for a unit that it has
  not run. So without an exit time the timer row says that no run is recorded,
  and the sweep's journal is not read.

  ```bash
  journalctl --user -u stale-scratch-sweep.service \
    --grep '^(would remove|removed) [0-9]+ directories, about ' \
    --no-pager -n 20 -o json \
    --output-fields=MESSAGE,_SYSTEMD_INVOCATION_ID
  ```

- The OOM notice read behind [restart attribution](#61-lody-memory):

  ```bash
  journalctl --user --since yesterday \
    MESSAGE_ID=fe6faa94e7774663a0da52717891d8ef + \
    _COMM=systemd CODE_FUNC=invoke_main_loop \
    --no-pager -n 2000 -o json --output-fields=MESSAGE,USER_UNIT
  ```

  It matches systemd's unit-out-of-memory notices and, after `+`, the lines of
  the function that logs "Reloading finished". A result of 2000 records may
  have dropped older ones.
- The newest-reload-line read, also [§6.1](#61-lody-memory):

  ```bash
  journalctl --user --boot _COMM=systemd CODE_FUNC=invoke_main_loop \
    --no-pager -n 1 -o json --output-fields=MESSAGE
  ```

- The exact
  `sudo -n -- /usr/bin/journalctl --system -u codegraph-engine.service …`
  vector, which uses `--system` so that an unreadable system journal cannot
  silently fall back to the owner's journal and return an empty success.
- A companion: the running interpreter, `-P`, `-m`, one of two fixed module
  names, `--json`, and optionally `--timeout` with a positive number.

The probe returns the exit status, the standard output, and whether the process
wrote to standard error. The error text is discarded, so a probe cannot leak
its complaint into a row. Callers distinguish a silent empty `journalctl` match
(exit status 1, no output) from a failure with `silent_empty` and
`probe_failed`.

### 3.2. Companion processes

The dashboard runs each companion in a child interpreter, so a hung or crashing
sampler cannot take the dashboard with it, and so each companion remains usable
alone. `-P` stops the interpreter prepending the working directory to its
import path. Without it, a directory containing a package named `sysdoctor`
could substitute for the installed one.

A companion's output is decoded with `parse_constant` and `parse_float` hooks
that reject `NaN`, infinities, and non-finite floats, then validated against
its version-1 contract. Any failure produces an explicit unavailable envelope.
The Cargo sampler and the build-limits collector therefore never publish a
partial or oversized document to the dashboard.

## 4. Cargo cache lock monitoring

Cargo serializes package-cache operations with two lock files below
`CARGO_HOME`.
[`/proc/locks`](https://man7.org/linux/man-pages/man5/proc_locks.5.html)
describes current lock state but has no acquisition timestamps, so the sampler
can report only observed wait spans.

### 4.1. Lock identity

The sampler reads `/proc/locks` once per sample, to a 16 MiB bound. It matches
records to the two configured paths by device major, device minor, and inode,
never by name. A missing path is reported as `missing`; an inaccessible
identity or an unclassifiable record makes the snapshot `partial` or
`unavailable`. The kernel's leading `->` marks a blocked request. Granted
shared and exclusive holders are counted separately from blocked read and write
requests. A queue count is null when the observer cannot establish it, and a
null is never rendered as zero.

### 4.2. Wait continuity

A blocked request is matched across samples by boot identity, PID, start-time
ticks from `/proc/PID/stat`, lock identity, and requested mode. The reported
span is the elapsed monotonic time between its first and latest matching
observations. The first observation is zero.

A track resets on PID reuse, boot change, lock replacement, monotonic-clock
regression, or a gap over 60 seconds. A waiter that disappears is not counted
as an acquisition: it may have acquired the lock, cancelled, exited, or been
missed between samples. Exact acquisition timing would need instrumentation at
Cargo's lock boundary, which is outside this tool.

### 4.3. State and bounds

State lives at `$XDG_CACHE_HOME/sysdoctor/cargo-cache.json`, in a `0700`
directory with a `0600` file, bounded to 1 MiB and 4,096 identities. A separate
private lock file provides a non-blocking observer lock, and writes go through
a same-directory temporary file and an atomic replace. The sampler never waits
for another sampler. Corrupt or oversized state is discarded
(`state_status=reset`). If the lock is contended or the state cannot be
written, the current queue is still reported, with wait spans unknown
(`state_status=contended` or `unavailable`).

Table 1 lists the resource bounds.

| Resource or operation     | Bound        |
| ------------------------- | -----------: |
| `/proc/locks` input       | 16 MiB       |
| Holder PIDs per lock      | 32           |
| Tracked waiter identities | 4,096        |
| State file                | 1 MiB        |
| Sample gap before reset   | 60 seconds   |
| Observer lock wait        | Non-blocking |

_Table 1: Cargo cache sampler bounds._

The sampler requires the host PID namespace, so that `/proc/locks` identities
and `/proc/PID/stat` refer to the same processes. It does not detect a
namespace mismatch. The snapshot contract is
[`schemas/cargo-cache-snapshot-v1.schema.json`](schemas/cargo-cache-snapshot-v1.schema.json).

## 5. Build-limits collection

`sysdoctor-buildlimits` reads live status and a journal summary through fixed
read-only probes whose JSON and metrics report schema `buildlimits_probe`
validates. The journal query uses a 15-minute window and a 10,000-record cap.
The collector caches the rendered report for up to 60 seconds under the private
cache directory.

The cache is secured before a query runs: if the lock or attempt marker cannot
be taken, the query is skipped. If storing a new result fails, the prior report
and attempt marker are retained, the result is marked stale or unconfirmed, and
retries are throttled to once per minute. Cache contention or a write failure
never blocks the live status probe. Capped history is marked explicitly,
optional pressure data is absent when there were no observations, and lifetime
high-water or drain counters are never presented as window deltas. Adapter
metrics are self-reported, so direct-fallback counts are not cache-hit rates.

Two live status shapes exist. `buildlimits` added the `admission` object in
commit `71146489`, so supervisors installed from earlier source omit it. No
release exists to map that commit to, and both it and its parent declare
version 0.1.0, so the commit is the boundary; any later release will contain
the object. `buildlimits_admission.read_admission` returns the object when it
is present, and otherwise tallies `groups[].state` and `queued` from the same
document, which is what the producer's own counters summarize. It derives no
readiness verdict. An unrecognized group state, or a group list whose length
differs from `held`, leaves all group counts unknown rather than short, and a
queue record without its `request` identifier leaves the queue length unknown.

`buildlimits_collect`, `buildlimits_probe`, `buildlimits_admission`, and
`buildlimits` are deliberately confined to this companion. They are not a
shared diagnostic library, and keeping them cohesive is why the companion is
allowed four modules.

## 6. Daemon and agent evidence

### 6.1. Lody memory

`lody_wasm.read_map` returns a `WasmMap`: the heap sizes, or the reason the
address-space map could not be read. A readable map without a recognized
reservation has neither. In both of those cases, once a process to measure has
been resolved, the row falls back to the external-memory proxy from the worker's
`[event-loop]` readings, and it names the failure only for the first.

When the unit's `MainPID` is the Lody supervisor, `lody_worker` resolves its
worker: the single direct child that runs the Lody CLI with `start`, whatever
follows. The CLI is recognized by its path: the `lody` command, the packaged
`lody/dist/index.js`, or a managed daemon's installed payload,
`daemon-managed/payloads/<digest>/index.js`, where the digest is 64 lower-case
hexadecimal digits. The data directory above it is not matched, because
`LODY_DATA_DIR` and the installation profile choose its name. A complete scan
that finds none means that the worker is not running, and the instance row says
so. Several candidates, or a scan that could not read or reach every entry,
leave it unresolved: the memory row is unavailable and the instance row says
`worker unknown` with the reason, rather than guessing. The supervisor pipes
the worker's console output, so the journal probe applies only to a directly
launched worker; otherwise readings come from `~/.lody/logs` lines newer than
the worker's procfs start time.

The log reader covers every recent log, including rotated `.log.gz` archives.
`lody_archive.gzip_tail` streams an archive, keeps only its newest 8 MiB, and
refuses to decompress past 128 MiB. At most the newest four archives are read.
A log that cannot be read to its end, an archive beyond the count bound, a
failed `stat`, and an unlistable directory count as failed reads: the row says
"Unavailable" when every read failed and "Partial" when some did. Discarded
content is a third state, distinct from a failed read, and the row says that
earlier content was not scanned.

`lody_instance.observe` makes one observation, which `lody_report` presents as
the `Lody instance` row and the `lody` JSON object. The dashboard reads the
clock at each end of its sample window and passes the later reading in, with
the places to read from, so presentation reads nothing. The daemon's start is
read once, from the unit's own property, and `lody_journal` reads the OOM
journal. A kill at the exit of an announced heap restart is named with it.
`lody_log_lines` turns Lody's log lines into typed events, and `lody_restarts`,
which is pure, counts each exit that the runner reports, and each worker start
that nothing explains, as one restart. At its failure limit the runner writes
the exit as a `Fatal:` line in place of a retry line; that counts as the same
restart would, once until a worker or a runner is next seen, because the runner
may log one fatal state again. A restart is dated by the crash; a crash whose
replacement has not started yet already counts. A remote restart is dated the
same way, at its own line, because the runner writes it after the old worker
has gone. The worker's heap-budget announcement is one with the exit that
follows it. A heap restart exits with status 1, so the runner reports it as a
crash; a remote restart accepted while the worker drains makes it exit with the
remote restart status instead, and that restart stays a `remote restart`. The
runner publishes a waiting retry again, when its runtime probe gives up or its
delay runs out, in whatever phase it is then in. So the same crash report with
no spawn or start since is the same exit; a replacement that dies without a
banner has its own spawn line, and counts. Without a log written today the
restarts are unknown. A partial scan gives a lower bound, which must be
certain. There, neither a crash report nor a start that no exit line reports is
counted until an earlier line of today has been read, though it still explains
what follows. Such a start also needs a worker of the present daemon to have
been seen before it, by its banner or its heap announcement: otherwise an
unread log may hold the runner's own start, and this is its first worker. So
whichever lines are unread, each restart listed is a replacement that a scan of
all of them counts. Its time and cause may differ, when the line that dates or
explains it is among the unread. The runner may publish a waiting crash again
while its retry timer pends, and a timer has no latest time to fire: after the
machine sleeps it fires late. So neither the phase nor the announced delay
dates a report. A spawn line does not count as an earlier line, because it may
belong to the same replacement, and a restart request counts by its own line.
The price is that the day's first crash goes uncounted when nothing earlier
from today was read, even at noon; the row says that the logs were only partly
read. A whole scan reads only logs written since an hour before midnight. It
does not guard against a report repeated from a log rotated before then: the
replacement still follows that report, and applying the partial-scan rule there
would hide the day's first crash on hosts whose logs were all read. `lody_oom`
attributes OOM kills from the unit journal and the rise of `memory.events`
`oom_kill` across the dashboard's sample window. Only lines led by the writing
component count, so quoted text in other log messages is not an event.

The journal evidence is the user manager's own notice that the kernel's OOM
killer took a process of the unit. The manager writes that notice again as each
daemon-reload finishes, although nothing was killed, so one read takes both
messages and `lody_kills.notices_no_reload_explains` drops a notice within a
second after "Reloading finished". The limit of that rule is that a real kill
in that second goes unlabelled. A read that returns as many records as it may
is reported as `OOM journal incomplete`, and a notice too close to its oldest
record to be cleared of a reload is dropped. The kernel journal is not read,
because that needs a group the user may not have.

The read matches indexed fields, never message text, so that it stays within
the probe's budget on a large journal: the notice by systemd's message ID for a
unit out of memory, and reload lines, which have no ID, by the function that
logs them (`CODE_FUNC=invoke_main_loop`, seen in systemd 257 and 258). That
name is internal to systemd. If a release changes it, no reload line is read,
and a repeated notice cannot be told from a kill. A day without a daemon-reload
is normal, so one notice with no reload line since yesterday reads as a kill.
Repeated notices with none cause a second read, of the newest line from that
function in this boot. If there is one, the name still matches and the notices
are kills. If there is none, or the read fails, the journal names no kill and
the row says `OOM journal cannot tell`, with the reason. The function logs only
reloads and re-executions, so a boot without either has no such line: repeated
real kills there read as `cannot tell`. A rise in the cgroup counter still
names a kill.

`lody_restart_scan` reads the logs for that parser in its own pass, over the
files that `lody_restart_files` finds and decodes. The shared 8 MiB budget
keeps only a log's newest part, which on a busy host hid the morning's
restarts. The pass streams every log written today line by line, keeps only the
matching lines, and stops at 256 MiB, 10 seconds (the listing included), 50,000
kept lines or 10,000 directory entries, reading the newest files first.

### 6.2. Agent turns

The Claude and Codex rows count turns from native lifecycle evidence, not from
process names. Ambiguity (several live processes sharing a working directory,
or an unmeasurable write time where the state depends on it) yields unknown,
and an unfinished Claude child no newer than its completed parent is stale.
Codex rollouts are classified by their own evidence and write time, without a
parent comparison. Other processes' arguments and conversation text are never
read into a row.

## 7. Failure modes and limits

- A missing capability (no systemd user manager, unreadable procfs, no
  journal permission) yields an unavailable row naming the capability class,
  not the raw error.
- Probe output is buffered, not streamed with a size bound. Each probe is
  bounded by its timeout.
- Procfs evidence is bound to a PID, so PID reuse inside one sampling window
  can mislead a single sample.
- The Lody journal read selects by `_PID=` and has no boot boundary.
- Cargo wait spans are observations. Sampling gaps and sub-interval waits are
  invisible.

## 8. Verification

Synthetic procfs, journal, log, and cache fixtures with injected clocks drive
every boundary without touching the host. Parametrized tests pin each allowlist
shape and rejection. Hypothesis property tests compare the allowlist with an
independent model, check that validators answer a boolean for any decoded JSON
value, and check the Lody log and WebAssembly parsers. A Syrupy snapshot pins
the build-limits row text. Process-boundary tests run the real build-limits
collector against fake producers and check each installed command's `--help`
from an unrelated directory.

## 9. Rationale and decisions

- **Companions as child interpreters, not imports.** The dashboard could call
  the samplers in-process. Running them as separate processes keeps their
  failures, state locks, and timeouts away from the dashboard, and keeps each
  independently runnable. The `-P -m` vector replaced the original
  run-a-sibling- script form when the flat scripts became a package.
- **Version-1 snapshot contracts.** The dashboard validates companion output
  rather than trusting it, so the two commands can change independently while
  the versioned envelope stays stable.
- **No Cargo lock acquisition.** A diagnostic that takes the lock it is
  measuring perturbs the measurement and can itself block builds.
- **Allowlist over sandboxing.** The fixed probe set is small enough to match
  exactly. Matching the full vector makes widening a reviewed change.
- **Lody rows follow the host rows.** They are what the tool is most often run
  to read, so they stay together near the top rather than at the end.
- **One disk row per filesystem.** `Disk /tmp` is left out when it is on the
  same device as `/`, because it would repeat the same figures. A device that
  cannot be identified is still reported.
- **Ten minutes and one day for agent turns.** A turn not written for 600 s is
  quiet, not dead: ten minutes is long enough that an ordinary reply or tool
  call does not look stopped. A child quiet or ended for 86,400 s is kept apart
  as stale or history, so that a long session's retained transcripts do not
  read as current work. Both are judgements, not measurements of any process.
