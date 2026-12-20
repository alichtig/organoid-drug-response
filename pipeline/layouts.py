"""Parse ``plate_layouts.xlsx`` into a well-by-well treatment map.

The workbook was formatted for people, not machines: merged cells, en-dash
ranges, section headings, and prose notes that carry load-bearing information.

The most important of those notes is the direction of the dilution series.
Layout A puts the *highest* concentration in the first column of each block;
Layout B puts the *lowest* there. Reading that backwards inverts every
dose-response curve on the plate while still producing a curve that fits, so it
would not look like an error -- it would look like a resistant model.

We therefore derive the direction from the sheet's own notes at parse time and
raise if the notes do not state it unambiguously. The alternative -- hardcoding
a direction per layout ID -- was rejected because a new layout, or a revision to
an existing one, would then be silently processed with a stale assumption. A
loud failure on an unrecognised note is the safer default. See DECISIONS.md.

As a second check, each sheet also contains a visual PLATE MAP of the same
assignment. We parse both and compare them: a disagreement means someone
hand-edited one and not the other.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.worksheet.worksheet import Worksheet

from pipeline.compounds import WellContent, canonicalise
from pipeline.units import Concentration, dilution_series, parse_concentration

PLATE_ROWS: str = "ABCDEFGHIJKLMNOP"
PLATE_COLUMNS: tuple[int, ...] = tuple(range(1, 25))

#: Hyphen-like characters Excel and typists produce in ranges such as "3-12".
_DASHES = "-\u2010\u2011\u2012\u2013\u2014\u2212"
_DASH_CLASS = f"[{re.escape(_DASHES)}]"

_CHANGE_LOG_SHEET = "Change log"


class LayoutError(ValueError):
    """Raised when a layout sheet cannot be interpreted safely."""


@dataclass(frozen=True)
class WellSpec:
    """What a single well of a layout contains, and at what dose."""

    well_id: str
    row: str
    column: int
    content: WellContent
    concentration_um: float | None
    concentration_raw: str
    block: int | None = None
    dose_index: int | None = None  # 1 = weakest dose in the series

    @property
    def is_treatment(self) -> bool:
        return self.content.is_treatment


@dataclass
class PlateLayout:
    """One layout sheet, resolved to 384 well specs."""

    layout_id: str
    revision: str
    ascending: bool
    notes: list[str]
    wells: dict[str, WellSpec] = field(default_factory=dict)
    map_disagreements: list[str] = field(default_factory=list)

    @property
    def dose_direction(self) -> str:
        return "lowest dose first" if self.ascending else "highest dose first"

    def compounds(self) -> set[str]:
        return {w.content.canonical_name for w in self.wells.values() if w.is_treatment}

    def wells_for(self, compound: str) -> list[WellSpec]:
        return [
            w
            for w in self.wells.values()
            if w.is_treatment and w.content.canonical_name == compound
        ]


def _text(cell_value: object) -> str:
    return "" if cell_value is None else str(cell_value).strip()


def _parse_int_range(raw: object) -> list[int]:
    """``"3-12"`` or ``"3\u201312"`` -> ``[3..12]``; ``"1"`` -> ``[1]``."""
    text = _text(raw)
    if not text:
        raise LayoutError("empty column range")
    match = re.fullmatch(rf"(\d+)\s*{_DASH_CLASS}\s*(\d+)", text)
    if match:
        start, end = int(match.group(1)), int(match.group(2))
        if start > end:
            raise LayoutError(f"reversed column range: {text!r}")
        return list(range(start, end + 1))
    if text.isdigit():
        return [int(text)]
    raise LayoutError(f"cannot parse column range: {text!r}")


def _parse_row_range(raw: object) -> list[str]:
    """``"A-P"`` or ``"A\u2013H"`` -> list of plate row letters."""
    text = _text(raw).upper()
    if not text:
        raise LayoutError("empty row range")
    match = re.fullmatch(rf"([A-P])\s*{_DASH_CLASS}\s*([A-P])", text)
    if match:
        start, end = PLATE_ROWS.index(match.group(1)), PLATE_ROWS.index(match.group(2))
        if start > end:
            raise LayoutError(f"reversed row range: {text!r}")
        return list(PLATE_ROWS[start : end + 1])
    if len(text) == 1 and text in PLATE_ROWS:
        return [text]
    raise LayoutError(f"cannot parse row range: {text!r}")


def _parse_fold(raw: object) -> float:
    """``"3-fold"`` (Layout A) and ``"1:3"`` (Layout B) both mean 3x steps."""
    text = _text(raw).lower()
    if not text:
        raise LayoutError("empty dilution factor")
    ratio = re.fullmatch(r"1\s*:\s*(\d+(?:\.\d+)?)", text)
    if ratio:
        return float(ratio.group(1))
    fold = re.fullmatch(rf"(\d+(?:\.\d+)?)\s*{_DASH_CLASS}?\s*fold", text)
    if fold:
        return float(fold.group(1))
    raise LayoutError(f"cannot parse dilution factor: {text!r}")


def _find_heading(ws: Worksheet, heading: str) -> int:
    """Row index of a section heading in column A."""
    for row in range(1, ws.max_row + 1):
        if _text(ws.cell(row=row, column=1).value).upper().startswith(heading.upper()):
            return row
    raise LayoutError(f"{ws.title}: no {heading!r} section found")


def _parse_notes(ws: Worksheet) -> list[str]:
    """Bullet lines from the Notes section."""
    notes: list[str] = []
    for row in range(1, ws.max_row + 1):
        text = _text(ws.cell(row=row, column=1).value)
        if text.startswith("\u2022"):
            notes.append(text.lstrip("\u2022 ").strip())
    return notes


def _direction_from_notes(notes: list[str], *, sheet: str) -> bool:
    """Return ``True`` when the series ascends across columns (lowest first).

    Requires exactly one of HIGHEST/LOWEST to be asserted about the first
    column. Silence or contradiction raises, because guessing here would invert
    results invisibly.
    """
    joined = " ".join(notes).lower()
    says_highest = bool(re.search(r"highest concentration in the first", joined))
    says_lowest = bool(re.search(r"lowest concentration in the first", joined))

    if says_highest and says_lowest:
        raise LayoutError(f"{sheet}: notes state both highest and lowest in the first column")
    if says_highest:
        return False
    if says_lowest:
        return True
    raise LayoutError(
        f"{sheet}: notes do not state which end of the dilution series is in the first "
        "column; refusing to guess the dose direction"
    )


def _stated_points(notes: list[str]) -> int | None:
    """``"10-point serial dilution"`` -> ``10``; ``None`` if not stated."""
    match = re.search(rf"(\d+)\s*{_DASH_CLASS}?\s*point", " ".join(notes).lower())
    return int(match.group(1)) if match else None


def _parse_controls(ws: Worksheet) -> list[tuple[str, int, WellContent, Concentration | None]]:
    """Rows of the CONTROLS table -> ``(row, column, content, concentration)``."""
    start = _find_heading(ws, "CONTROLS")
    header = start + 1
    expected = ["columns", "rows", "content"]
    actual = [_text(ws.cell(row=header, column=c).value).lower() for c in range(1, 4)]
    if actual != expected:
        raise LayoutError(f"{ws.title}: unexpected CONTROLS header {actual}")

    out: list[tuple[str, int, WellContent, Concentration | None]] = []
    for row in range(header + 1, ws.max_row + 1):
        cols_cell = _text(ws.cell(row=row, column=1).value)
        if not cols_cell:
            break
        columns = _parse_int_range(cols_cell)
        rows = _parse_row_range(ws.cell(row=row, column=2).value)
        content = canonicalise(ws.cell(row=row, column=3).value)
        conc_value = ws.cell(row=row, column=4).value
        conc_unit = ws.cell(row=row, column=5).value
        concentration = (
            parse_concentration(conc_value, conc_unit)
            if _text(conc_value) and _text(conc_unit)
            else None
        )
        for r in rows:
            for c in columns:
                out.append((r, c, content, concentration))
    if not out:
        raise LayoutError(f"{ws.title}: CONTROLS table is empty")
    return out


@dataclass
class _Treatment:
    rows: list[str]
    content: WellContent
    top: Concentration
    fold: float
    blocks: list[list[int]]


def _parse_treatments(ws: Worksheet) -> list[_Treatment]:
    """Rows of the TREATMENTS table.

    Each compound occupies a merged pair of spreadsheet rows, one per plate row.
    openpyxl exposes a merged value only at the range's top-left cell, so a blank
    compound cell means "same compound as the row above".
    """
    start = _find_heading(ws, "TREATMENTS")
    header = start + 1
    header_text = [_text(ws.cell(row=header, column=c).value).lower() for c in range(1, 8)]
    if "compound" not in header_text:
        raise LayoutError(f"{ws.title}: unexpected TREATMENTS header {header_text}")
    # Layout A calls it "Top conc"; Layout B calls it "Max conc". Both mean the
    # strongest dose in the series, so we locate the column rather than assume.
    conc_col = next(
        (i + 1 for i, h in enumerate(header_text) if h in {"top conc", "max conc"}), None
    )
    if conc_col is None:
        raise LayoutError(f"{ws.title}: no 'Top conc'/'Max conc' column in {header_text}")

    treatments: list[_Treatment] = []
    for row in range(header + 1, ws.max_row + 1):
        plate_row = _text(ws.cell(row=row, column=1).value).upper()
        if not plate_row or plate_row not in PLATE_ROWS:
            break
        compound_cell = ws.cell(row=row, column=2).value
        if _text(compound_cell):
            treatments.append(
                _Treatment(
                    rows=[plate_row],
                    content=canonicalise(compound_cell),
                    top=parse_concentration(
                        ws.cell(row=row, column=conc_col).value,
                        ws.cell(row=row, column=conc_col + 1).value,
                    ),
                    fold=_parse_fold(ws.cell(row=row, column=conc_col + 2).value),
                    blocks=[
                        _parse_int_range(ws.cell(row=row, column=conc_col + 3).value),
                        _parse_int_range(ws.cell(row=row, column=conc_col + 4).value),
                    ],
                )
            )
        elif treatments:
            treatments[-1].rows.append(plate_row)
        else:
            raise LayoutError(f"{ws.title}: treatment row {row} has no compound")
    if not treatments:
        raise LayoutError(f"{ws.title}: TREATMENTS table is empty")
    return treatments


def _parse_plate_map(ws: Worksheet) -> dict[str, str]:
    """The visual PLATE MAP grid -> ``{well_id: raw label}``, for cross-checking."""
    try:
        start = _find_heading(ws, "PLATE MAP")
    except LayoutError:
        return {}
    header = start + 1
    columns: dict[int, int] = {}
    for col in range(2, ws.max_column + 1):
        text = _text(ws.cell(row=header, column=col).value)
        if text.isdigit():
            columns[col] = int(text)
    if not columns:
        return {}

    mapping: dict[str, str] = {}
    for row in range(header + 1, ws.max_row + 1):
        plate_row = _text(ws.cell(row=row, column=1).value).upper()
        if plate_row not in PLATE_ROWS:
            continue
        for col, number in columns.items():
            label = _text(ws.cell(row=row, column=col).value)
            if label:
                mapping[f"{plate_row}{number}"] = label
    return mapping


def _revision(ws: Worksheet) -> str:
    for row in range(1, 5):
        text = _text(ws.cell(row=row, column=1).value)
        if text.lower().startswith("rev"):
            return text
    return ""


def build_layout(ws: Worksheet, layout_id: str) -> PlateLayout:
    """Resolve one worksheet into a :class:`PlateLayout` of 384 wells."""
    notes = _parse_notes(ws)
    ascending = _direction_from_notes(notes, sheet=ws.title)
    layout = PlateLayout(
        layout_id=layout_id, revision=_revision(ws), ascending=ascending, notes=notes
    )

    for row, column, content, concentration in _parse_controls(ws):
        well_id = f"{row}{column}"
        layout.wells[well_id] = WellSpec(
            well_id=well_id,
            row=row,
            column=column,
            content=content,
            concentration_um=concentration.to_um() if concentration else None,
            concentration_raw=concentration.raw_text if concentration else "",
        )

    stated = _stated_points(notes)
    for treatment in _parse_treatments(ws):
        top_um = treatment.top.to_um()
        if top_um is None:
            raise LayoutError(
                f"{ws.title}: treatment {treatment.content.raw_name!r} has a non-molar "
                f"top concentration ({treatment.top})"
            )
        for block_index, columns in enumerate(treatment.blocks, start=1):
            points = len(columns)
            if stated is not None and points != stated:
                raise LayoutError(
                    f"{ws.title}: notes state a {stated}-point series but block "
                    f"{block_index} of {treatment.content.canonical_name} spans "
                    f"{points} columns"
                )
            series = dilution_series(
                top_um, points=points, fold=treatment.fold, ascending=ascending
            )
            for position, (column, conc_um) in enumerate(zip(columns, series), start=1):
                dose_index = position if ascending else points - position + 1
                for plate_row in treatment.rows:
                    well_id = f"{plate_row}{column}"
                    if well_id in layout.wells:
                        raise LayoutError(
                            f"{ws.title}: {well_id} is assigned twice "
                            f"({layout.wells[well_id].content.canonical_name} and "
                            f"{treatment.content.canonical_name})"
                        )
                    layout.wells[well_id] = WellSpec(
                        well_id=well_id,
                        row=plate_row,
                        column=column,
                        content=treatment.content,
                        concentration_um=conc_um,
                        concentration_raw=f"{conc_um:g} uM (from {treatment.top})",
                        block=block_index,
                        dose_index=dose_index,
                    )

    missing = [
        f"{r}{c}" for r in PLATE_ROWS for c in PLATE_COLUMNS if f"{r}{c}" not in layout.wells
    ]
    if missing:
        raise LayoutError(
            f"{ws.title}: {len(missing)} wells unassigned, first few {missing[:6]}"
        )

    layout.map_disagreements = _cross_check_plate_map(ws, layout)
    return layout


def _cross_check_plate_map(ws: Worksheet, layout: PlateLayout) -> list[str]:
    """Compare the spec-derived assignment against the sheet's visual map."""
    disagreements: list[str] = []
    for well_id, label in _parse_plate_map(ws).items():
        spec = layout.wells.get(well_id)
        if spec is None:
            disagreements.append(f"{well_id}: in plate map ({label}) but not in spec tables")
            continue
        try:
            mapped = canonicalise(label)
        except Exception:  # noqa: BLE001 - unknown label is itself the finding
            disagreements.append(f"{well_id}: plate map label {label!r} is not a known compound")
            continue
        if mapped.canonical_name != spec.content.canonical_name:
            disagreements.append(
                f"{well_id}: plate map says {mapped.canonical_name}, "
                f"spec tables say {spec.content.canonical_name}"
            )
    return disagreements


def parse_layouts(path: str | Path) -> dict[str, PlateLayout]:
    """Parse every layout sheet in the workbook, keyed by canonical layout ID."""
    workbook = load_workbook(Path(path), data_only=True)
    layouts: dict[str, PlateLayout] = {}
    for ws in workbook.worksheets:
        if ws.title == _CHANGE_LOG_SHEET:
            continue
        layout_id = canonical_layout_id(ws.title)
        layouts[layout_id] = build_layout(ws, layout_id)
    if not layouts:
        raise LayoutError(f"{path}: no layout sheets found")
    return layouts


def canonical_layout_id(raw: object) -> str:
    """``"A"``, ``"layout b"``, ``"Layout A"`` -> ``"LAYOUT-A"``.

    The run sheet spells layout IDs four different ways; everything downstream
    uses this canonical form.
    """
    text = re.sub(r"\s+", "", _text(raw).upper()).replace("_", "")
    text = re.sub(rf"{_DASH_CLASS}", "", text)
    match = re.fullmatch(r"(?:LAYOUT)?([A-Z])", text)
    if not match:
        raise LayoutError(f"cannot parse layout ID: {raw!r}")
    return f"LAYOUT-{match.group(1)}"
