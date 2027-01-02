Feature: Scratch sweep and uv cache prune rows
  The dashboard says whether each user timer is doing its work, in the table
  and in the JSON output.

  Scenario: Both timers ran and succeeded
    Given both timers are installed and their last runs succeeded
    And the sweep's last run reported "removed 2 directories, about 9 bytes; kept 1"
    When the dashboard is run
    Then the "Scratch sweep" row starts "Healthy (oneshot idle); "
    And the "uv cache prune" row starts "Healthy (oneshot idle); "
    And no row mentions a dry run

  Scenario: The sweep's last run failed
    Given both timers are installed and their last runs succeeded
    But the sweep's service failed with exit status 1
    When the dashboard is run
    Then the "Scratch sweep" row starts "WARNING: service failed; "
    And the "uv cache prune" row starts "Healthy (oneshot idle); "
    And no row mentions a dry run

  Scenario: A host without the timers
    Given neither timer is installed
    When the dashboard is run
    Then the "Scratch sweep" row starts "Not installed"
    And the "uv cache prune" row starts "Not installed"

  Scenario: The sweep's last run was a dry run
    Given both timers are installed and their last runs succeeded
    And the sweep's last run reported "would remove 3 directories, about 9 bytes; kept 1"
    When the dashboard is run
    Then the "Scratch sweep" row starts "Healthy (oneshot idle); "
    And the "Scratch sweep" row mentions "dry run: would remove 3 directories"
