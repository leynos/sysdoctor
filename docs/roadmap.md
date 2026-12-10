# sysdoctor roadmap

This roadmap lists follow-up work carried from the source import. It follows
Goals, Ideas, Steps, and Tasks (GIST) and makes no date commitments. The
imported behaviour is the baseline: none of these tasks is needed to use the
tool, and each must preserve the documented contracts.

## 1. Reduce the import baseline

Idea: if the duplicated test arrangements and the few repeated production
helpers are consolidated without changing assertions, the duplication allowlist
can shrink to its deliberate entries.

### 1.1. Consolidate repeated arrangements

- [ ] 1.1.1. Share the companion snapshot fixtures used by the cache, write,
  probe, and dashboard tests.
  - See the
    [import duplication follow-up](developers-guide.md#import-duplication-follow-up).
  - Success: the matching `tool.duplication_gate.allow` entries are removed and
    `make lint` passes.
- [ ] 1.1.2. Parameterize the near-identical Lody memory and log-scan scenarios.
  - Success: the matching entries are removed, and each scenario's distinct
    assertion remains visible in its test.
- [ ] 1.1.3. Review the procfs readers in `procfs.py` and `lody_worker.py`, and
  the row formatters in `buildlimits.py`, for a behaviour-preserving shared
  helper.
  - Success: the production allowlist entries are removed with unchanged test
    results.

## 2. Tighten the probe boundary

Idea: if probe output is read with a byte bound, every external read has both a
time and a size limit, matching the sampler's own bounds.

### 2.1. Bound probe output

- [ ] 2.1.1. Stream probe output with a size limit instead of buffering it.
  - See [design §7](design-doc.md#7-failure-modes-and-limits).
  - Success: an oversized probe reports unavailable, and a test pins the bound.
- [ ] 2.1.2. Select the Lody journal read by boot as well as by PID.
  - Success: a reused PID from an earlier boot cannot supply readings.
- [ ] 2.1.3. Bind procfs evidence to process identity (PID plus start time)
  where a row currently trusts the PID alone.
  - Success: a test that reuses a PID within one window reports unknown.

## 3. Add the JSON contract for the dashboard

Idea: if the dashboard's own JSON document has a published schema, as the Cargo
cache snapshot does, consumers can validate it.

### 3.1. Publish schemas

- [ ] 3.1.1. Publish version-1 schemas for the dashboard and build-limits
  documents next to the Cargo cache schema.
  - Success: tests validate real output against each schema.
