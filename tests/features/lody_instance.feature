Feature: Restarts of the Lody worker
  The daemon's runner replaces its worker without the unit restarting, so the
  dashboard reads the replacements from Lody's logs and the OOM journal.

  Scenario: A worker that the OOM killer took is counted and named
    Given the daemon started this morning and its runner has a worker
    And today's log records a crash that the journal shows was an OOM kill
    When the dashboard command prints its table
    Then the instance row gives the daemon's start and the replacement's
    And the instance row counts 1 restart today at 13:00 for an OOM kill

  Scenario: The same observation is given as JSON
    Given the daemon started this morning and its runner has a worker
    And today's log records a crash that the journal shows was an OOM kill
    When the dashboard command prints JSON
    Then the lody object gives the daemon's start and the worker
    And it lists 1 complete restart at 13:00 for an OOM kill

  Scenario: Without a log for today the restarts are not counted
    Given the daemon started this morning and its runner has a worker
    And there is no log for today
    When the dashboard command prints its table
    Then the instance row says the restarts today are unavailable

  Scenario: Without a log for today JSON gives no list
    Given the daemon started this morning and its runner has a worker
    And there is no log for today
    When the dashboard command prints JSON
    Then the lody object gives null restarts and does not call them complete

  Scenario: A runner between workers is said to have none running
    Given the daemon started this morning and its runner has no worker
    And today's log records only a worker's start
    When the dashboard command prints its table
    Then the instance row says the worker is not running

  Scenario: Repeated notices without any reload record name no kill
    Given the daemon started this morning and its runner has a worker
    And today's log records two crashes beside two notices and no reload record
    When the dashboard command prints its table
    Then the instance row says the OOM journal cannot tell
