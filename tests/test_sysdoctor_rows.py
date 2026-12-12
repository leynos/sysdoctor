"""Keep the dashboard's sampled rows total when a sample is incomplete."""

import sysdoctor.rows as rows_api


def test_unequal_cpu_samples_report_unavailable() -> None:
    """A single unreadable sample must not raise from the row builder."""
    before = {"cpu": [], "vm": {}, "time": 0.0}
    after = {"cpu": [1] * 8, "vm": {}, "time": 1.0}

    label, assessment = rows_api.cpu_row(before, after)

    assert label == "CPU", "the row must still be rendered"
    assert assessment.endswith("CPU sample unavailable"), assessment


def test_equal_cpu_samples_report_the_sampled_shares() -> None:
    """A complete pair still yields the idle and I/O-wait shares."""
    before = {"cpu": [100, 100, 100, 100, 100, 200, 100, 100], "vm": {}, "time": 0.0}
    after = {"cpu": [200, 200, 200, 300, 200, 400, 200, 200], "vm": {}, "time": 1.0}

    _label, assessment = rows_api.cpu_row(before, after)

    assert "sampled idle 20%" in assessment, assessment
    assert "I/O wait 10%" in assessment, "delta 3 and 4 are 200 and 100 of 1000"
