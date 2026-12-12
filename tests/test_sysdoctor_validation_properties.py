"""Check that malformed companion telemetry is rejected without raising.

The companions' output is a decoded, untrusted document. Its validators must
answer a boolean for any input, never an incidental ``TypeError`` from a field
access.
"""

from hypothesis import given
from hypothesis import strategies as st

import sysdoctor.buildlimits_snapshot as buildlimits_snapshot_api
import sysdoctor.cargo_snapshot as cargo_snapshot_api
import sysdoctor.cargo_validation as validation_api

JSON_VALUES = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats() | st.text(max_size=8),
    lambda children: (
        st.lists(children, max_size=3)
        | st.dictionaries(st.text(max_size=8), children, max_size=3)
    ),
    max_leaves=6,
)


@given(value=JSON_VALUES)
def test_cargo_lock_rows_answer_without_raising(value: object) -> None:
    """Any decoded value is accepted or rejected, never an incidental error."""
    result = validation_api.valid_lock_row(
        value, set(cargo_snapshot_api.CARGO_LOCK_NAMES)
    )

    assert isinstance(result, bool), f"{value!r} must yield a decision"


@given(value=JSON_VALUES)
def test_cargo_lock_counts_answer_without_raising(value: object) -> None:
    """A row's counters are checked for any decoded value."""
    assert isinstance(validation_api.valid_lock_counts(value), bool), (
        f"{value!r} must yield a decision"
    )


@given(value=JSON_VALUES)
def test_buildlimits_assessments_answer_without_raising(value: object) -> None:
    """An assessment section is bounded for any decoded value."""
    result = buildlimits_snapshot_api._valid_assessments(value)

    assert isinstance(result, bool), f"{value!r} must yield a decision"
