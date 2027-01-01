Feature: The installed sysdoctor command
  The table an operator reads says when a measurement could not be taken.

  Scenario: A Lody process whose map cannot be read is named in its row
    Given a host whose Lody unit runs a process with no readable map
    When the installed sysdoctor command runs
    Then the command exits with status 0
    And the "Lody memory" row contains "WASM map unavailable (not found)"
