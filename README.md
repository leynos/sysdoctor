# sysdoctor

*Read-only health diagnostics for Linux build and agent hosts.*

`sysdoctor` prints one table, or one JSON document, that shows host resources,
service state, compile admission, Cargo package-cache lock queues, agent
activity, and cleanup scheduling. It never changes a service, takes a lock, or
starts a build, and it says "unavailable" rather than guessing when it cannot
tell.

______________________________________________________________________

## Why sysdoctor?

A stalled build rarely has one cause. Compiler admission can be healthy while a
Cargo command waits on the package-cache lock; a quiet journal can mean
"nothing happened" or "no permission to read".

- See the signals side by side, and refresh them with `watch`.
- Keep unknown, unavailable, and zero apart: a missing observation is never
  shown as an empty queue.
- Run it as an ordinary user, with bounded reads and no daemon.

______________________________________________________________________

## Quick start

### Installation

From a checkout, with [uv](https://docs.astral.sh/uv/) installed:

```bash
uv tool install --python 3.14 .
```

The tools require Linux and Python 3.14 or newer, and use only the Python
standard library at runtime. See the
[installation guide](docs/users-guide.md#install-from-a-checkout) for a virtual
environment alternative.

### Basic usage

Print one snapshot, then watch it refresh:

```bash
sysdoctor
watch -n 5 sysdoctor
```

Emit JSON for scripts:

```bash
sysdoctor --json
```

The package also installs `sysdoctor-cargo-cache` and `sysdoctor-buildlimits`,
the samplers the dashboard runs. Run them directly to inspect their raw output.

______________________________________________________________________

## Features

- Host memory, swap, CPU, disk, and pressure-stall rows.
- Cargo package-cache lock holders, queue depth, and observed wait spans.
- Build-limits admission, latency, outcome, and pressure assessments.
- Agent turn counts, mold linker concurrency, and daemon memory.
- Fixed, allowlisted probes with timeouts; failures stay local to their row.

______________________________________________________________________

## Learn more

- [Users' guide](docs/users-guide.md) – installation, commands, and output.
- [Technical design](docs/design-doc.md) – architecture, invariants, and
  limits.
- [Developer guide](docs/developers-guide.md) – development and validation.
- [Migration guide](docs/migration-guide.md) – the import from `dev-env-rocky`.
- [Documentation contents](docs/contents.md) – the complete documentation
  index.

______________________________________________________________________

## Licence

ISC – see [LICENSE](LICENSE).

______________________________________________________________________

## Contributing

Contributions are welcome. Read the [developer guide](docs/developers-guide.md)
and [repository instructions](AGENTS.md) before changing code or documentation.
