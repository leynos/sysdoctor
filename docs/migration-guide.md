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
