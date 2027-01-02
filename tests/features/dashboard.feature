Feature: The installed sysdoctor command
  The table an operator reads says when a measurement could not be taken.

  Scenario: A Lody process whose map cannot be read is named in its row
    Given a host whose Lody unit runs a process with no readable map
    And a caller whose own Cargo home holds cache locks
    When the installed sysdoctor command runs
    Then the command exits with status 0
    And the "Lody memory" row contains "WASM map unavailable (not found)"
    # The caller's locks are out of sight: the fixture's Cargo home is empty.
    And the "Cargo cache" row contains ".package-cache: missing"
    # The one Codex worker exists only in the fixture process table.
    And the "Codex agents" row contains "0 working, 0 quiet ≥10m, 0 idle, 0 ended early, 1 unknown; sub-agents: 0"
    And the "Claude agents" row contains "top-level: 0 working, 0 quiet ≥10m, 0 idle, 0 ended early, 0 unknown"
