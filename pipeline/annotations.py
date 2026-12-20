"""Load the hand-transcribed bench-note annotations.

See ``annotations/bench_notes.toml`` for the rationale. In short: the bench
notes carry facts that change reported results, but they are free text. Rather
than parse prose at runtime, a human transcribes each consequential note into
TOML with the quote it rests on, and the pipeline reads only that.

This module validates the transcription and exposes it as typed records. It is
deliberately strict -- an unknown ``kind``, a malformed scope, or a missing
field for a given kind raises -- because a typo in the annotations file would
otherwise silently drop a correction the whole run depends on.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from pathlib import Path

from pipeline.corrections import Confidence
from pipeline.identifiers import canonical_model_id, canonical_plate_barcode

PLATE_ROWS: str = "ABCDEFGHIJKLMNOP"
PLATE_COLUMNS: tuple[int, ...] = tuple(range(1, 25))

DEFAULT_ANNOTATIONS_PATH = Path("annotations/bench_notes.toml")
SUPPORTED_SCHEMA_VERSION = 1


class AnnotationKind(StrEnum):
    """What the pipeline should do about a transcribed note."""

    CORRECT_FIELD = "correct_field"        # replace a recorded value
    FLAG_CONFLICT = "flag_conflict"        # records disagree; do not choose
    ROTATE_180 = "rotate_180"              # plate was read upside down
    EXCLUDE_WELLS = "exclude_wells"        # drop wells from analysis
    SUPERSEDE_READ = "supersede_read"      # prefer one of several reads
    FLAG_PLATE = "flag_plate"              # keep, but mark for attention
    FLAG_MODEL = "flag_model"              # caveat attached to a model
    NO_DATA_EXPECTED = "no_data_expected"  # absence is explained
    NO_ACTION = "no_action"                # read and considered, no effect


#: Fields each kind must carry, beyond the common ones.
_REQUIRED_FIELDS: dict[AnnotationKind, tuple[str, ...]] = {
    AnnotationKind.CORRECT_FIELD: ("plate", "field", "from_value", "to_value"),
    AnnotationKind.FLAG_CONFLICT: ("plate", "field", "from_value"),
    AnnotationKind.ROTATE_180: ("plate",),
    AnnotationKind.EXCLUDE_WELLS: ("plate", "scope"),
    AnnotationKind.SUPERSEDE_READ: ("plate", "superseded_read_time", "preferred_read_time"),
    AnnotationKind.FLAG_PLATE: ("plate",),
    AnnotationKind.FLAG_MODEL: ("model",),
    AnnotationKind.NO_DATA_EXPECTED: ("plate",),
    AnnotationKind.NO_ACTION: (),
}

_COMMON_FIELDS: tuple[str, ...] = (
    "id",
    "kind",
    "reason",
    "source_entry",
    "source_quote",
    "confidence",
)


class AnnotationError(ValueError):
    """Raised when the annotations file is malformed or inconsistent."""


@dataclass(frozen=True)
class Annotation:
    """One transcribed bench note, with its provenance."""

    id: str
    kind: AnnotationKind
    reason: str
    source_entry: str
    source_quote: str
    confidence: Confidence
    plate: str = ""
    model: str = ""
    scope: str = "plate"
    field_name: str = ""
    from_value: str = ""
    to_value: str = ""
    superseded_read_time: datetime | None = None
    preferred_read_time: datetime | None = None
    corroboration: str = ""
    source_file: str = ""

    @property
    def evidence(self) -> str:
        """A citation suitable for the correction log."""
        return f"{self.source_file} [{self.source_entry}] {self.id}: \u201c{self.source_quote}\u201d"

    def wells(self) -> list[str]:
        """Expand ``scope`` into the well IDs it covers."""
        return scope_to_wells(self.scope)


def scope_to_wells(scope: str) -> list[str]:
    """``"row:P"`` -> P1..P24; ``"well:F17"`` -> ``["F17"]``; ``"plate"`` -> all 384."""
    text = str(scope).strip()
    if text == "plate":
        return [f"{r}{c}" for r in PLATE_ROWS for c in PLATE_COLUMNS]

    row_match = re.fullmatch(r"row:([A-Pa-p])", text)
    if row_match:
        row = row_match.group(1).upper()
        return [f"{row}{c}" for c in PLATE_COLUMNS]

    column_match = re.fullmatch(r"column:(\d{1,2})", text)
    if column_match:
        column = int(column_match.group(1))
        if column not in PLATE_COLUMNS:
            raise AnnotationError(f"column out of range in scope {scope!r}")
        return [f"{r}{column}" for r in PLATE_ROWS]

    well_match = re.fullmatch(r"well:([A-Pa-p])(\d{1,2})", text)
    if well_match:
        row, column = well_match.group(1).upper(), int(well_match.group(2))
        if column not in PLATE_COLUMNS:
            raise AnnotationError(f"column out of range in scope {scope!r}")
        return [f"{row}{column}"]

    raise AnnotationError(
        f"cannot parse scope {scope!r}; expected 'plate', 'row:X', 'column:N' or 'well:XN'"
    )


def rotate_well_180(well_id: str) -> str:
    """Map a well to its position when the plate is loaded rotated 180 degrees.

    ``A1`` <-> ``P24``, ``A24`` <-> ``P1``. Applied to MC384-10235 (BN-003).
    """
    match = re.fullmatch(r"([A-P])(\d{1,2})", str(well_id).strip().upper())
    if not match:
        raise AnnotationError(f"not a 384-well label: {well_id!r}")
    row, column = match.group(1), int(match.group(2))
    if column not in PLATE_COLUMNS:
        raise AnnotationError(f"column out of range: {well_id!r}")
    new_row = PLATE_ROWS[len(PLATE_ROWS) - 1 - PLATE_ROWS.index(row)]
    new_column = PLATE_COLUMNS[-1] - column + PLATE_COLUMNS[0]
    return f"{new_row}{new_column}"


def _parse_timestamp(value: object, *, annotation_id: str, field_label: str) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value))
    except ValueError as exc:
        raise AnnotationError(
            f"{annotation_id}: {field_label} is not an ISO timestamp: {value!r}"
        ) from exc


def _build(raw: dict[str, object], *, source_file: str, seen: set[str]) -> Annotation:
    for name in _COMMON_FIELDS:
        if not str(raw.get(name, "")).strip():
            raise AnnotationError(f"annotation is missing required field {name!r}: {raw!r}")

    annotation_id = str(raw["id"]).strip()
    if annotation_id in seen:
        raise AnnotationError(f"duplicate annotation id {annotation_id!r}")
    seen.add(annotation_id)

    try:
        kind = AnnotationKind(str(raw["kind"]).strip())
    except ValueError as exc:
        raise AnnotationError(
            f"{annotation_id}: unknown kind {raw['kind']!r}; "
            f"known kinds are {sorted(k.value for k in AnnotationKind)}"
        ) from exc

    try:
        confidence = Confidence(str(raw["confidence"]).strip())
    except ValueError as exc:
        raise AnnotationError(
            f"{annotation_id}: unknown confidence {raw['confidence']!r}"
        ) from exc

    for name in _REQUIRED_FIELDS[kind]:
        if not str(raw.get(name, "")).strip():
            raise AnnotationError(
                f"{annotation_id}: kind {kind} requires field {name!r}"
            )

    plate = str(raw.get("plate", "")).strip()
    model = str(raw.get("model", "")).strip()
    scope = str(raw.get("scope", "plate")).strip() or "plate"
    scope_to_wells(scope)  # validate eagerly so a typo fails at load, not mid-run

    return Annotation(
        id=annotation_id,
        kind=kind,
        reason=" ".join(str(raw["reason"]).split()),
        source_entry=str(raw["source_entry"]).strip(),
        source_quote=str(raw["source_quote"]).strip(),
        confidence=confidence,
        plate=canonical_plate_barcode(plate) if plate else "",
        model=canonical_model_id(model) if model else "",
        scope=scope,
        field_name=str(raw.get("field", "")).strip(),
        from_value=str(raw.get("from_value", "")).strip(),
        to_value=str(raw.get("to_value", "")).strip(),
        superseded_read_time=_parse_timestamp(
            raw.get("superseded_read_time"), annotation_id=annotation_id,
            field_label="superseded_read_time",
        ),
        preferred_read_time=_parse_timestamp(
            raw.get("preferred_read_time"), annotation_id=annotation_id,
            field_label="preferred_read_time",
        ),
        corroboration=" ".join(str(raw.get("corroboration", "")).split()),
        source_file=source_file,
    )


@dataclass
class AnnotationSet:
    """Every annotation from the file, with lookups the pipeline needs."""

    annotations: list[Annotation] = field(default_factory=list)
    source_file: str = ""

    def __len__(self) -> int:
        return len(self.annotations)

    def __iter__(self):
        return iter(self.annotations)

    def by_id(self, annotation_id: str) -> Annotation:
        for annotation in self.annotations:
            if annotation.id == annotation_id:
                return annotation
        raise KeyError(annotation_id)

    def for_plate(self, barcode: str) -> list[Annotation]:
        canonical = canonical_plate_barcode(barcode)
        return [a for a in self.annotations if a.plate == canonical]

    def for_model(self, model_id: str) -> list[Annotation]:
        canonical = canonical_model_id(model_id)
        return [a for a in self.annotations if a.model == canonical]

    def of_kind(self, kind: AnnotationKind) -> list[Annotation]:
        return [a for a in self.annotations if a.kind == kind]

    def is_rotated(self, barcode: str) -> bool:
        return any(a.kind is AnnotationKind.ROTATE_180 for a in self.for_plate(barcode))

    def excluded_wells(self, barcode: str) -> dict[str, Annotation]:
        """Well ID -> the annotation that excludes it."""
        excluded: dict[str, Annotation] = {}
        for annotation in self.for_plate(barcode):
            if annotation.kind is AnnotationKind.EXCLUDE_WELLS:
                for well_id in annotation.wells():
                    excluded[well_id] = annotation
        return excluded

    def superseded_reads(self, barcode: str) -> list[Annotation]:
        return [
            a for a in self.for_plate(barcode) if a.kind is AnnotationKind.SUPERSEDE_READ
        ]

    def plates_with_no_data(self) -> set[str]:
        return {
            a.plate for a in self.of_kind(AnnotationKind.NO_DATA_EXPECTED) if a.plate
        }

    def actionable(self) -> list[Annotation]:
        """Annotations that change processing, excluding the no-effect records."""
        inert = {AnnotationKind.NO_ACTION}
        return [a for a in self.annotations if a.kind not in inert]


def load_annotations(path: str | Path = DEFAULT_ANNOTATIONS_PATH) -> AnnotationSet:
    """Load and validate the annotations file."""
    path = Path(path)
    if not path.exists():
        raise AnnotationError(f"annotations file not found: {path}")
    with path.open("rb") as handle:
        document = tomllib.load(handle)

    version = document.get("schema_version")
    if version != SUPPORTED_SCHEMA_VERSION:
        raise AnnotationError(
            f"{path}: schema_version {version!r} is not supported "
            f"(expected {SUPPORTED_SCHEMA_VERSION})"
        )

    source_file = str(document.get("source_file", "")).strip()
    raw_entries = document.get("annotation", [])
    if not raw_entries:
        raise AnnotationError(f"{path}: contains no annotations")

    seen: set[str] = set()
    annotations = [_build(raw, source_file=source_file, seen=seen) for raw in raw_entries]
    return AnnotationSet(annotations=annotations, source_file=source_file)
