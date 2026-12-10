# Documentation contents

This page indexes the sysdoctor documentation. Browse the guides below.

## Project guides

- [Technical design](design-doc.md) explains the probe boundary, the companion
  samplers, the Cargo cache lock model, and the failure semantics.
- [Repository layout](repository-layout.md) describes the package modules and
  test assets.
- [Users' guide](users-guide.md) covers installation, the three commands, JSON
  output, cache state, and the CodeGraph journal permission.
- [Cargo cache snapshot schema](schemas/cargo-cache-snapshot-v1.schema.json)
  defines the version-1 document that `sysdoctor-cargo-cache` prints.
- [Developer guide](developers-guide.md) explains the source import, the
  contributor workflow, and points maintainers to script automation standards.
- [Migration guide](migration-guide.md) records the move from flat scripts in
  `dev-env-rocky` and from the generated greeting package.
- [Roadmap](roadmap.md) lists follow-up work carried from the import.
- [Documentation style guide](documentation-style-guide.md) defines the
  spelling, structure, Markdown, Architecture Decision Record (ADR), Request
  for Comments (RFC), and roadmap conventions used by this documentation set.

## Engineering practice

- [Complexity antipatterns and refactoring strategies](complexity-antipatterns-and-refactoring-strategies.md)
  explains cognitive complexity, the bumpy-road antipattern, and refactoring
  approaches for maintainable code.
- [Scripting standards](scripting-standards.md) explains the preferred Python
  scripting stack, command execution patterns, and test expectations for helper
  scripts.
