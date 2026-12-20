"""Parse LumiScan 9000 plate-reader export files.

One export file is a *reader session* and may contain several plates. For each
plate the file has a metadata header followed by a 16 x 24 grid of raw
luminescence values (rows A-P, columns 1-24).

Design notes (see DECISIONS.md):

* The reader writes non-numeric tokens for wells it could not measure. These
  are kept as an explicit ``flag`` on the well and the numeric value is left as
  ``None``. They are never coerced to 0.0, which would read downstream as
  complete cell kill and silently invent a result.
* Plate headers and session headers use *different* date formats
  (``MM/DD/YYYY hh:mm:ss`` vs ISO ``YYYY-MM-DD hh:mm:ss``). Both are parsed
  into real datetimes so later stages never re-parse strings.
* Parsing is strict about shape: a plate whose grid is not exactly 16 x 24, or
  that repeats or omits a row, raises instead of returning partial data.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

PLATE_ROWS: str = "ABCDEFGHIJKLMNOP"
PLATE_COLUMNS: tuple[int, ...] = tuple(range(1, 25))
WELLS_PER_PLATE: int = len(PLATE_ROWS) * len(PLATE_COLUMNS)  # 384

#: Tokens the reader writes instead of a number, mapped to the flag we store.
#: ``overflow`` means the detector saturated (signal too high to quantify);
#: ``not_read`` means no measurement was produced at all.
NON_NUMERIC_TOKENS: dict[str, str] = {
    "OVRFLW": "overflow",
    "OVERFLOW": "overflow",
    "OVER": "overflow",
    "SATURATED": "overflow",
    "-": "not_read",
    "--": "not_read",
    "NA": "not_read",
    "N/A": "not_read",
    "NAN": "not_read",
    "": "not_read",
}

_PLATE_BLOCK = re.compile(
    r"^\[Plate\s+(?P<index>\d+)\s+of\s+(?P<total>\d+)\]\s*$(?P<body>.*?)^\[End Plate\s+(?P=index)\]\s*$",
    re.MULTILINE | re.DOTALL,
)
_HEADER_LINE = re.compile(r"^(?P<key>[^:\t]+?):\s*(?P<value>.*?)\s*$")
_GRID_LINE = re.compile(r"^(?P<row>[A-P])\t(?P<rest>.*)$")


class ReaderExportError(ValueError):
    """Raised when an export file cannot be parsed into complete plates."""


@dataclass(frozen=True)
class WellReading:
    """One well of one plate read."""

    row: str
    column: int
    raw_token: str
    value: float | None
    flag: str | None = None

    @property
    def well_id(self) -> str:
        """Canonical well label, e.g. ``A1`` or ``P24``."""
        return f"{self.row}{self.column}"

    @property
    def is_measured(self) -> bool:
        return self.value is not None


@dataclass
class PlateRead:
    """One plate read: its header metadata plus 384 well readings."""

    plate_id_raw: str
    read_time: datetime | None
    protocol: str | None
    integration_time_s: float | None
    gain: str | None
    chamber_temp_c: float | None
    units: str | None
    source_file: str
    plate_index: int
    plates_in_file: int
    session_start: datetime | None
    session_operator: str | None
    instrument_serial: str | None
    software_version: str | None
    wells: list[WellReading] = field(default_factory=list)
    header: dict[str, str] = field(default_factory=dict)

    @property
    def flagged_wells(self) -> list[WellReading]:
        return [w for w in self.wells if w.flag is not None]

    def value_at(self, well_id: str) -> float | None:
        """Look up a single well by label, e.g. ``value_at("F17")``."""
        well_id = well_id.strip().upper()
        match = re.fullmatch(r"([A-P])(\d{1,2})", well_id)
        if not match:
            raise KeyError(f"not a 384-well label: {well_id!r}")
        row, column = match.group(1), int(match.group(2))
        for well in self.wells:
            if well.row == row and well.column == column:
                return well.value
        raise KeyError(f"well not present in plate: {well_id}")


def _parse_datetime(text: str) -> datetime | None:
    """Parse the two timestamp styles the reader emits.

    ``11/06/2026 14:05:47`` (plate header) and ``2026-11-06 14:02:11``
    (session header). Returns ``None`` rather than guessing on anything else.
    """
    text = text.strip()
    for fmt in ("%m/%d/%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%m/%d/%Y %H:%M", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def _parse_float(text: str | None) -> float | None:
    if text is None:
        return None
    try:
        return float(text.strip())
    except (TypeError, ValueError):
        return None


def _parse_well_token(token: str) -> tuple[float | None, str | None]:
    """Turn one grid cell into ``(value, flag)``.

    A numeric token yields ``(value, None)``. A known non-numeric token yields
    ``(None, flag)``. An unrecognised token yields ``(None, "unparsed")`` so it
    surfaces in logs instead of vanishing.
    """
    stripped = token.strip()
    normalised = stripped.upper()
    if normalised in NON_NUMERIC_TOKENS:
        return None, NON_NUMERIC_TOKENS[normalised]
    try:
        return float(stripped), None
    except ValueError:
        return None, "unparsed"


def _parse_grid(body: str, *, source: str, plate_label: str) -> list[WellReading]:
    """Extract the 16 x 24 grid from a plate block body."""
    wells: list[WellReading] = []
    seen_rows: list[str] = []

    for line in body.splitlines():
        match = _GRID_LINE.match(line)
        if not match:
            continue
        row = match.group("row")
        cells = match.group("rest").split("\t")
        if len(cells) != len(PLATE_COLUMNS):
            raise ReaderExportError(
                f"{source}: {plate_label} row {row} has {len(cells)} columns, "
                f"expected {len(PLATE_COLUMNS)}"
            )
        if row in seen_rows:
            raise ReaderExportError(f"{source}: {plate_label} repeats row {row}")
        seen_rows.append(row)
        for column, token in zip(PLATE_COLUMNS, cells):
            value, flag = _parse_well_token(token)
            wells.append(
                WellReading(row=row, column=column, raw_token=token.strip(), value=value, flag=flag)
            )

    missing = [r for r in PLATE_ROWS if r not in seen_rows]
    if missing:
        raise ReaderExportError(
            f"{source}: {plate_label} is missing row(s) {''.join(missing)}"
        )
    if len(wells) != WELLS_PER_PLATE:
        raise ReaderExportError(
            f"{source}: {plate_label} produced {len(wells)} wells, expected {WELLS_PER_PLATE}"
        )
    return wells


def _parse_headers(text: str) -> dict[str, str]:
    """Collect ``Key: value`` lines, ignoring grid and bracket lines."""
    headers: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip() or line.startswith("[") or line.startswith("<>") or "\t" in line:
            continue
        match = _HEADER_LINE.match(line)
        if match:
            headers[match.group("key").strip()] = match.group("value").strip()
    return headers


def parse_reader_export(path: str | Path) -> list[PlateRead]:
    """Parse one export file into a list of :class:`PlateRead`.

    Raises :class:`ReaderExportError` if the file declares plates it does not
    contain, or if any plate's grid is malformed.
    """
    path = Path(path)
    text = path.read_text(encoding="utf-8-sig")
    source = path.name

    session = _parse_headers(text.split("[Plate", 1)[0])
    session_start = _parse_datetime(session.get("Session Start", ""))
    operator = session.get("Operator")
    serial = session.get("Instrument S/N")
    software = session.get("Software Version")

    plates: list[PlateRead] = []
    declared_total: int | None = None

    for block in _PLATE_BLOCK.finditer(text):
        index = int(block.group("index"))
        total = int(block.group("total"))
        declared_total = total
        body = block.group("body")
        header = _parse_headers(body)
        plate_label = f"plate {index} ({header.get('Plate ID', 'unknown ID')})"

        plate_id = header.get("Plate ID")
        if not plate_id:
            raise ReaderExportError(f"{source}: {plate_label} has no 'Plate ID' header")

        plates.append(
            PlateRead(
                plate_id_raw=plate_id,
                read_time=_parse_datetime(header.get("Read Time", "")),
                protocol=header.get("Protocol"),
                integration_time_s=_parse_float(header.get("Integration Time (s)")),
                gain=header.get("Gain"),
                chamber_temp_c=_parse_float(header.get("Chamber Temp (C)")),
                units=header.get("Units"),
                source_file=source,
                plate_index=index,
                plates_in_file=total,
                session_start=session_start,
                session_operator=operator,
                instrument_serial=serial,
                software_version=software,
                wells=_parse_grid(body, source=source, plate_label=plate_label),
                header=header,
            )
        )

    if not plates:
        raise ReaderExportError(f"{source}: no plate blocks found")
    if declared_total is not None and len(plates) != declared_total:
        raise ReaderExportError(
            f"{source}: file declares {declared_total} plates but {len(plates)} parsed"
        )
    return plates


def parse_reader_exports(directory: str | Path, pattern: str = "*.txt") -> list[PlateRead]:
    """Parse every export in a directory, sorted by filename for determinism."""
    directory = Path(directory)
    plates: list[PlateRead] = []
    for path in sorted(directory.glob(pattern)):
        plates.extend(parse_reader_export(path))
    return plates
