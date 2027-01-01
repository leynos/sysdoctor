Feature: Compile admission from an older supervisor
  Supervisors without the admission object list only held groups and waiting
  requests, so the counts come from those lists.

  Scenario: A saturated pool with a queue is counted without a readiness verdict
    Given an older supervisor holding 4 of 4 slots
    And it lists the groups "running, running, running, server-drain"
    And it lists 3 waiting requests
    When the companion reports compile admission
    Then the row shows "running 3, draining 0, server-drain 1, queued 3"
    And the row gives no readiness verdict
    And the live status is passed on as received

  Scenario: A group list that contradicts the held slots is not counted
    Given an older supervisor holding 4 of 4 slots
    And it lists no groups
    And it lists 3 waiting requests
    When the companion reports compile admission
    Then the row shows "running n/a, draining n/a, server-drain n/a, queued 3"
    And the row gives no readiness verdict
