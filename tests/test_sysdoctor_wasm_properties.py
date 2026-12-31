"""Check range and journal-order invariants in the sysdoctor diagnostic.

Use the existing Lody memory fixtures to exercise the installed script.
"""

import json
import typing as typ
from itertools import pairwise

import pytest
from hypothesis import example, given
from hypothesis import strategies as st
from test_sysdoctor_lody_memory import UNIT, _line, _maps, _probe

import sysdoctor.lody as lody_api
import sysdoctor.lody_wasm as wasm_api

if typ.TYPE_CHECKING:
    from pathlib import Path

MIB = 1 << 20
MAP_START = 0x7F0000000000


@pytest.mark.parametrize("reservation_mib", [8192, 10240])
@pytest.mark.parametrize(
    "map_case",
    [("r--p", "---p", 0), ("rw-p", "r--p", 0), ("rw-p", "---p", 1)],
)
def test_reservation_near_matches_use_the_journal_proxy(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    reservation_mib: int,
    map_case: tuple[str, str, int],
) -> None:
    """Reject maps that differ from a valid reservation in one property."""
    writable_mode, guard_mode, guard_gap_mib = map_case
    proc_root = _maps(tmp_path, 3711, reservation_mib=reservation_mib)
    writable_end = MAP_START + 3711 * MIB
    guard_start = writable_end + guard_gap_mib * MIB
    guard_end = MAP_START + reservation_mib * MIB
    (proc_root / UNIT["MainPID"] / "maps").write_text(
        f"{MAP_START:x}-{writable_end:x} {writable_mode} 00000000 00:00 0\n"
        f"{guard_start:x}-{guard_end:x} {guard_mode} 00000000 00:00 0\n"
    )

    measure = wasm_api.read_map
    assert measure(UNIT["MainPID"], proc_root) == wasm_api.WasmMap(), (
        f"{reservation_mib} MiB near match ({writable_mode}, {guard_mode}, "
        f"gap {guard_gap_mib} MiB) must not be measured as WASM"
    )
    row, _calls = _probe(monkeypatch, (0, _line(4500, 800), False), proc_root=proc_root)
    assert row.startswith(
        "WARNING: near the 4 GiB WASM limit (warns at 3584 MiB); "
        "non-ArrayBuffer external 3700 MiB (peak 3700)"
    ), "An unrecognized map must warn from the journal proxy"
    assert "WASM heap" not in row, "A near match must not claim a live WASM reading"


@given(
    reservation_mib=st.sampled_from((8192, 10240)),
    accessible_mib=st.integers(min_value=64, max_value=4095),
    fragment_count=st.integers(min_value=1, max_value=8),
)
def test_adjacent_fragments_preserve_accessible_memory_size(
    tmp_path_factory: pytest.TempPathFactory,
    reservation_mib: int,
    accessible_mib: int,
    fragment_count: int,
) -> None:
    """Splitting a writable map into adjacent pieces cannot shrink WASM."""
    proc_root = _maps(
        tmp_path_factory.mktemp("wasm-fragments"),
        accessible_mib,
        reservation_mib=reservation_mib,
    )
    boundaries = [
        MAP_START + (accessible_mib * index // fragment_count) * MIB
        for index in range(fragment_count + 1)
    ]
    lines = [
        f"{start:x}-{end:x} rw-p 00000000 00:00 0"
        for start, end in pairwise(boundaries)
    ]
    lines.append(
        f"{boundaries[-1]:x}-{MAP_START + reservation_mib * MIB:x} "
        "---p 00000000 00:00 0"
    )
    (proc_root / UNIT["MainPID"] / "maps").write_text("\n".join(lines) + "\n")

    measure = wasm_api.read_map
    assert measure(UNIT["MainPID"], proc_root).sizes == (accessible_mib,), (
        f"Adjacent fragments lost {accessible_mib} MiB across {fragment_count} maps"
    )


@example(reservation_mib=8192, offset_mib=4, accessible_mib=512)
@example(reservation_mib=8192, offset_mib=5, accessible_mib=512)
@example(reservation_mib=10240, offset_mib=-4, accessible_mib=512)
@example(reservation_mib=10240, offset_mib=-5, accessible_mib=512)
@given(
    reservation_mib=st.sampled_from((8192, 10240)),
    offset_mib=st.integers(min_value=-6, max_value=6),
    accessible_mib=st.integers(min_value=64, max_value=4095),
)
def test_wasm_reservation_tolerance_has_four_mib_boundary(
    tmp_path_factory: pytest.TempPathFactory,
    reservation_mib: int,
    offset_mib: int,
    accessible_mib: int,
) -> None:
    """Accept either observed span within four MiB, then reject its neighbour."""
    proc_root = _maps(
        tmp_path_factory.mktemp("wasm-tolerance"),
        accessible_mib,
        reservation_mib=reservation_mib + offset_mib,
    )

    measure = wasm_api.read_map
    expected = (accessible_mib,) if abs(offset_mib) <= 4 else ()
    assert measure(UNIT["MainPID"], proc_root).sizes == expected, (
        f"Reservation offset {offset_mib} MiB crossed the four MiB boundary"
    )


@given(
    order=st.permutations((0, 1, 2, 3, 4)),
    older_external=st.integers(min_value=700, max_value=1800),
    newer_external=st.integers(min_value=2500, max_value=5000),
)
def test_irrelevant_journal_position_cannot_change_latest_reading(
    order: list[int], older_external: int, newer_external: int
) -> None:
    """Choose the newest timestamp regardless of input order and noise."""
    lines = [
        _line(older_external, 100, age=600),
        _line(newer_external, 500, age=60),
        "not json",
        json.dumps({"MESSAGE": "unrelated activity", "__REALTIME_TIMESTAMP": "1"}),
        json.dumps({"MESSAGE": "[event-loop] incomplete", "__REALTIME_TIMESTAMP": "1"}),
    ]
    output = "\n".join(lines[index] for index in order)

    readings = lody_api._lody_readings(output)
    assert [values["external"] for _, values in readings] == [
        older_external,
        newer_external,
    ], f"Journal order {order} changed the timestamp order"
    assert readings[-1][1]["external"] - readings[-1][1]["buffers"] == (
        newer_external - 500
    ), "The latest reading must subtract its own ArrayBuffer allocation"


def test_memory_row_clamps_a_future_journal_timestamp() -> None:
    """Clock skew cannot make the latest reading appear to have negative age."""
    readings = lody_api._lody_readings(_line(2848, 848))
    stamp, _values = readings[-1]

    row = lody_api._lody_memory_row(
        wasm_api.WasmMap(), readings, failed=False, observed_at=stamp - 120
    )

    assert row.startswith("non-ArrayBuffer external 2000 MiB (peak 2000); "), (
        "The fallback row must retain the latest proxy and peak"
    )
    assert row.endswith("(0m ago)"), "Future journal time must clamp to zero age"
