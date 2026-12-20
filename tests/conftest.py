"""Shared test fixtures."""
from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

PLATE_ROWS = "ABCDEFGHIJKLMNOP"


def build_grid(value: int = 1000, overrides: dict[str, str] | None = None) -> str:
    """Build a tab-separated 16 x 24 grid, optionally overriding single wells.

    ``overrides`` maps a well label (``"F17"``) to the literal token to write
    there, so tests can inject reader tokens such as ``OVRFLW``.
    """
    overrides = overrides or {}
    lines = ["<>\t" + "\t".join(str(c) for c in range(1, 25))]
    for row in PLATE_ROWS:
        cells = [overrides.get(f"{row}{c}", str(value)) for c in range(1, 25)]
        lines.append(row + "\t" + "\t".join(cells))
    return "\n".join(lines)


def build_export(
    plates: list[tuple[str, str]],
    *,
    session_start: str = "2026-11-06 14:02:11",
    operator: str = "jkim",
) -> str:
    """Build a whole export file from ``[(plate_id, grid), ...]``."""
    head = textwrap.dedent(
        f"""\
        LumiScan 9000 Data Export
        Software Version: 2.3.1
        Instrument S/N: LS9-00412
        Session Start: {session_start}
        Operator: {operator}
        """
    )
    blocks = []
    for i, (plate_id, grid) in enumerate(plates, start=1):
        blocks.append(
            textwrap.dedent(
                f"""
                [Plate {i} of {len(plates)}]
                Plate ID: {plate_id}
                Read Time: 11/06/2026 14:0{i}:47
                Protocol: CTG_384_LUM_0.5s
                Integration Time (s): 0.50
                Gain: AUTO
                Chamber Temp (C): 23.9
                Units: RLU

                """
            )
            + grid
            + f"\n[End Plate {i}]\n"
        )
    return head + "".join(blocks) + "\nSession End: 2026-11-06 14:21:40\n"


@pytest.fixture
def write_export(tmp_path: Path):
    """Return a helper that writes an export file and gives back its path."""

    def _write(content: str, name: str = "LS9_test.txt") -> Path:
        path = tmp_path / name
        path.write_text(content, encoding="utf-8")
        return path

    return _write
