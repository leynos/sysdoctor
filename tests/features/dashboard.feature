Feature: The installed sysdoctor command
  The table an operator reads says when a measurement could not be taken.

  Scenario: A Lody process whose map cannot be read is named in its row
    Given a host whose Lody unit runs a process with no readable map
    When the installed sysdoctor command runs
    Then the command exits with status 0
    And the "Lody memory" row contains "WASM map unavailable (not found)"
    # The one Codex worker exists only in the fixture process table.
    And the "Codex agents" row contains "0 active, 0 idle, 1 unknown; sub-agents: 0"
    And the "Claude agents" row contains "top-level: 0 active, 0 idle, 0 unknown"
