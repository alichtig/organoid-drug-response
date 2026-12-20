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


# --- plate-layout workbook fixtures -------------------------------------------------

def build_layout_sheet(
    workbook,
    title: str,
    *,
    direction_note: str,
    treatments: list[tuple[str, str, float, str, str, str, str]],
    controls: list[tuple[str, str, str, object, object]],
    points_note: str = "10-point serial dilution.",
    revision: str = "Rev 1 \u00b7 created by TEST 2026-01-01",
    plate_map: dict[str, str] | None = None,
):
    """Build a layout worksheet shaped like the real ones.

    ``treatments`` rows are
    ``(plate_row, compound, top_conc, unit, dilution, block1_cols, block2_cols)``.
    A compound spanning two plate rows is expressed as a second tuple whose
    compound field is ``""``, mirroring how merged cells read in openpyxl.
    ``controls`` rows are ``(columns, rows, content, conc, unit)``.
    """
    ws = workbook.create_sheet(title)
    ws["A1"] = f"Test layout {title}"
    ws["A2"] = revision

    row = 4
    ws.cell(row=row, column=1, value="CONTROLS")
    row += 1
    for col, head in enumerate(["Columns", "Rows", "Content", "Conc", "Units"], start=1):
        ws.cell(row=row, column=col, value=head)
    row += 1
    for columns, rows_, content, conc, unit in controls:
        ws.cell(row=row, column=1, value=columns)
        ws.cell(row=row, column=2, value=rows_)
        ws.cell(row=row, column=3, value=content)
        ws.cell(row=row, column=4, value=conc)
        ws.cell(row=row, column=5, value=unit)
        row += 1

    row += 1
    ws.cell(row=row, column=1, value="TREATMENTS")
    row += 1
    for col, head in enumerate(
        ["Plate rows", "Compound", "Top conc", "Units", "Dilution", "Block 1 cols", "Block 2 cols"],
        start=1,
    ):
        ws.cell(row=row, column=col, value=head)
    row += 1
    for plate_row, compound, top, unit, dilution, b1, b2 in treatments:
        ws.cell(row=row, column=1, value=plate_row)
        if compound:
            ws.cell(row=row, column=2, value=compound)
            ws.cell(row=row, column=3, value=top)
            ws.cell(row=row, column=4, value=unit)
            ws.cell(row=row, column=5, value=dilution)
            ws.cell(row=row, column=6, value=b1)
            ws.cell(row=row, column=7, value=b2)
        row += 1

    row += 1
    ws.cell(row=row, column=1, value="Notes")
    row += 1
    for note in (points_note, direction_note):
        if note:
            ws.cell(row=row, column=1, value=f"\u2022 {note}")
            row += 1

    if plate_map:
        row += 1
        ws.cell(row=row, column=1, value="PLATE MAP (visual reference)")
        row += 1
        for c in range(1, 25):
            ws.cell(row=row, column=c + 1, value=str(c))
        header_row = row
        for i, plate_row in enumerate("ABCDEFGHIJKLMNOP", start=1):
            ws.cell(row=header_row + i, column=1, value=plate_row)
            for c in range(1, 25):
                label = plate_map.get(f"{plate_row}{c}")
                if label:
                    ws.cell(row=header_row + i, column=c + 1, value=label)
    return ws


#: A complete 8-compound / 384-well layout in the style of Layout A.
FULL_TREATMENTS_A = [
    ("A", "Trametinib", 1, "\u00b5M", "3-fold", "3\u201312", "13\u201322"),
    ("B", "", None, None, None, None, None),
    ("C", "Sotorasib", 10, "uM", "3-fold", "3\u201312", "13\u201322"),
    ("D", "", None, None, None, None, None),
    ("E", "Gemcitabine", 1, "\u00b5M", "3-fold", "3\u201312", "13\u201322"),
    ("F", "", None, None, None, None, None),
    ("G", "Oxaliplatin", 30, "\u00b5M", "3-fold", "3\u201312", "13\u201322"),
    ("H", "", None, None, None, None, None),
    ("I", "5-FU", 100, "\u00b5M", "3-fold", "3\u201312", "13\u201322"),
    ("J", "", None, None, None, None, None),
    ("K", "Paclitaxel", 100, "nM", "3-fold", "3\u201312", "13\u201322"),
    ("L", "", None, None, None, None, None),
    ("M", "Olaparib", 30, "\u03bcM", "3-fold", "3\u201312", "13\u201322"),
    ("N", "", None, None, None, None, None),
    ("O", "osimertinib", 1000, "nM", "3-fold", "3\u201312", "13\u201322"),
    ("P", "", None, None, None, None, None),
]

CONTROLS_A = [
    ("1\u20132", "A\u2013P", "DMSO (vehicle)", 0.1, "% v/v"),
    ("23\u201324", "A\u2013P", "Staurosporine (kill control)", 10, "\u00b5M"),
]
