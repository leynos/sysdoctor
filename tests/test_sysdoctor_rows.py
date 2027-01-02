"""Keep the dashboard's sampled rows total when a sample is incomplete."""

import typing as typ

import pytest

import sysdoctor.procfs as procfs_api
import sysdoctor.rows as rows_api

if typ.TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def fixed_load(monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer the CPU row's load read, so that no test reads the host's."""

    def read(path: Path) -> str:
        """Give a load for the one file that the row reads."""
        assert path.as_posix() == "/proc/loadavg", path
        return "9.87 6.54 3.21 1/1 4242\n"

    monkeypatch.setattr(procfs_api, "read", read)


pytestmark = pytest.mark.usefixtures(fixed_load.__name__)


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

    assert assessment.startswith("load 9.87/6.54/3.21 "), "the load is the fixture's"
    assert "sampled idle 20%" in assessment, assessment
    assert "I/O wait 10%" in assessment, "delta 3 and 4 are 200 and 100 of 1000"
