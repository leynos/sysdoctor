"""Read a process's WebAssembly memories from its address-space map.

``lody`` asks this module for one observation of a process. The result keeps a
map that could not be read apart from a readable map that shows no recognized
reservation, so the dashboard can say why a direct measurement is missing.
"""

import dataclasses
import itertools
import typing as typ

if typ.TYPE_CHECKING:
    from pathlib import Path

WASM_LIMIT_MIB = 4096
# Isolated writable-plus-guard spans cover 8 GiB. Adjacent inaccessible
# reservations can coalesce in procfs, producing the observed 10 GiB span.
WASM_RESERVATIONS_MIB = (8192, 10240)
WASM_RESERVATION_TOLERANCE_MIB = 4


@dataclasses.dataclass(frozen=True, slots=True)
class WasmMap:
    """What one read of a process's address-space map showed.

    ``sizes`` holds accessible memory sizes in MiB, largest first.
    ``unavailable`` names why the map could not be read, and is empty after a
    successful read.
    """

    sizes: tuple[int, ...] = ()
    unavailable: str = ""


def _map_spans(lines: list[str]) -> list[tuple[int, int, str]]:
    """Parse map ranges and join adjacent ranges with the same access mode.

    Parameters
    ----------
    lines : list[str]
        Lines from a process's address-space map.

    Returns
    -------
    list[tuple[int, int, str]]
        Start, end and access mode for each contiguous span.
    """
    spans: list[tuple[int, int, str]] = []
    for line in lines:
        fields = line.split()
        try:
            start, _separator, end = fields[0].partition("-")
            span = (int(start, 16), int(end, 16), fields[1])
        except IndexError, ValueError:
            continue
        # The kernel may list adjacent ranges separately after memory grows.
        join_key = (spans[-1][1], spans[-1][2]) if spans else None
        if join_key == (span[0], span[2]):
            spans[-1] = (spans[-1][0], span[1], span[2])
        else:
            spans.append(span)
    return spans


def _is_wasm_reservation(
    writable: tuple[int, int, str],
    guard: tuple[int, int, str],
) -> bool:
    """Recognize the observed writable span followed by its reserved guard.

    Parameters
    ----------
    writable : tuple[int, int, str]
        Span that the runtime can write.
    guard : tuple[int, int, str]
        Span immediately after it.

    Returns
    -------
    bool
        Whether the pair matches one of the observed reservation layouts.
    """
    base, top, mode = writable
    gap, limit, gap_mode = guard
    return (
        mode == "rw-p"
        and gap_mode == "---p"
        and top == gap
        and any(
            abs(((limit - base) >> 20) - reservation) <= WASM_RESERVATION_TOLERANCE_MIB
            for reservation in WASM_RESERVATIONS_MIB
        )
    )


def _read_failure(error: OSError) -> str:
    """Name a failed map read without echoing the path or the system's text.

    Returns
    -------
    str
        A fixed reason: ``not found``, ``permission denied`` or ``read failed``.
    """
    if isinstance(error, FileNotFoundError | ProcessLookupError):
        return "not found"
    return "permission denied" if isinstance(error, PermissionError) else "read failed"


def read_map(pid: str, proc_root: Path) -> WasmMap:
    """Measure a process's WebAssembly memories from its address-space map.

    Parameters
    ----------
    pid : str
        Process identifier whose map is read.
    proc_root : Path
        Directory containing the process's address-space map.

    Returns
    -------
    WasmMap
        The sizes found, or why the map could not be read. A readable map with
        no recognized reservation has neither.

    Examples
    --------
    >>> from pathlib import Path
    >>> read_map("0", Path("/nonexistent"))
    WasmMap(sizes=(), unavailable='not found')
    """
    try:
        lines = (proc_root / pid / "maps").read_text(errors="replace").splitlines()
    except OSError as error:
        return WasmMap(unavailable=_read_failure(error))
    spans = _map_spans(lines)
    sizes = [
        (writable[1] - writable[0]) >> 20
        for writable, guard in itertools.pairwise(spans)
        if _is_wasm_reservation(writable, guard)
    ]
    return WasmMap(sizes=tuple(sorted(sizes, reverse=True)))


def describe(wasm: WasmMap) -> str:
    """Render one map observation for the Lody memory row.

    Parameters
    ----------
    wasm : WasmMap
        The observation to render.

    Returns
    -------
    str
        The measured heaps, why they could not be measured, or an empty string
        for a readable map without a reservation.

    Examples
    --------
    >>> describe(WasmMap(unavailable="permission denied"))
    'WASM map unavailable (permission denied)'
    """
    if wasm.unavailable:
        return f"WASM map unavailable ({wasm.unavailable})"
    return _summary(wasm.sizes) if wasm.sizes else ""


def _summary(sizes: tuple[int, ...]) -> str:
    """Describe measured WebAssembly memories, largest first.

    Parameters
    ----------
    sizes : tuple[int, ...]
        Accessible memory sizes in MiB, largest first.

    Returns
    -------
    str
        The largest memory against the 32-bit limit, then any others.
    """
    largest, *others = sizes
    summary = (
        f"WASM heap {largest}/{WASM_LIMIT_MIB} MiB "
        f"({100 * largest / WASM_LIMIT_MIB:.0f}%)"
    )
    return f"{summary}, other WASM {sum(others)} MiB" if sum(others) else summary
