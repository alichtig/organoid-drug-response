"""Load ``model_registry.csv`` and ``run_sheet.csv`` into curated records.

This is where the identifier, annotation and correction layers meet. The run
sheet was filled in by hand at the bench and disagrees with itself, with the
registry, and with the bench notes in several places; every reconciliation here
emits a correction naming its evidence.

Date resolution depends on the plate reader (see
``pipeline.identifiers.infer_day_first``), so the caller must supply the read
date the instrument recorded for each plate. That makes the reader exports a
prerequisite of loading the run sheet, which is a real ordering constraint in
the pipeline rather than an accident of implementation.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from pipeline.annotations import AnnotationKind, AnnotationSet
from pipeline.corrections import Action, Confidence, CorrectionLog
from pipeline.identifiers import (
    DateError,
    IdentifierError,
    canonical_model_id,
    canonical_operator,
    canonical_plate_barcode,
    date_candidates,
    infer_day_first,
    resolve_date,
)
from pipeline.layouts import canonical_layout_id

DATA_GUIDE = "docs/data_guide.md identifier table"


class RunSheetError(ValueError):
    """Raised when the run sheet cannot be loaded at all."""


@dataclass(frozen=True)
class Model:
    """One row of the organoid model registry."""

    model_id: str
    tissue: str
    diagnosis: str
    established_date: date | None
    status: str
    raw_model_id: str = ""

    @property
    def is_active(self) -> bool:
        return self.status.strip().lower() == "active"


@dataclass(frozen=True)
class PlateRun:
    """One plate run, after canonicalisation and reconciliation."""

    plate_barcode: str
    model_id: str
    layout_id: str
    seeded_date: date | None
    treated_date: date | None
    read_date: date | None
    operator: str
    comments: str
    expects_data: bool = True
    issues: tuple[str, ...] = ()

    @property
    def is_complete(self) -> bool:
        return all((self.seeded_date, self.treated_date, self.read_date))


@dataclass
class RunSheet:
    """Every plate run, plus the registry they refer to."""

    runs: list[PlateRun] = field(default_factory=list)
    models: dict[str, Model] = field(default_factory=dict)

    def __len__(self) -> int:
        return len(self.runs)

    def __iter__(self):
        return iter(self.runs)

    def by_barcode(self, barcode: str) -> PlateRun:
        canonical = canonical_plate_barcode(barcode)
        for run in self.runs:
            if run.plate_barcode == canonical:
                return run
        raise KeyError(canonical)

    def expecting_data(self) -> list[PlateRun]:
        return [r for r in self.runs if r.expects_data]

    def model_for(self, barcode: str) -> Model | None:
        return self.models.get(self.by_barcode(barcode).model_id)

    def unscreened_models(self) -> set[str]:
        """Registry models that no plate in this batch screened."""
        screened = {r.model_id for r in self.runs}
        return set(self.models) - screened

    def plates_expecting_data_without_reads(self, results) -> list[str]:
        """Plates the bench expected data for, where no reader export arrived.

        A missing export is either an unexplained gap or a plate recorded as
        discarded (``expects_data = False``). Only the former is reportable --
        MC384-10239 is explained by BN-007 and must not be warned about on every
        run, or the warning stops meaning anything.
        """
        read_barcodes = {getattr(r, "plate_barcode", None) for r in results}
        return sorted(
            run.plate_barcode
            for run in self.runs
            if run.expects_data and run.plate_barcode not in read_barcodes
        )


def load_model_registry(path: str | Path, log: CorrectionLog) -> dict[str, Model]:
    """Load the model registry, canonicalising IDs."""
    path = Path(path)
    models: dict[str, Model] = {}
    with path.open(newline="", encoding="utf-8-sig") as handle:
        for line_number, row in enumerate(csv.DictReader(handle), start=2):
            raw_id = (row.get("Model ID") or "").strip()
            if not raw_id:
                continue
            try:
                model_id = canonical_model_id(raw_id)
            except IdentifierError as exc:
                raise RunSheetError(f"{path.name} line {line_number}: {exc}") from exc
            if model_id != raw_id:
                log.record(
                    entity="models",
                    record_id=model_id,
                    field="model_id",
                    original_value=raw_id,
                    corrected_value=model_id,
                    action=Action.CANONICALISED,
                    reason="reformatted to the documented model ID pattern",
                    evidence=DATA_GUIDE,
                    confidence=Confidence.CERTAIN,
                )
            if model_id in models:
                raise RunSheetError(f"{path.name}: duplicate model {model_id}")

            established = (row.get("Date Established") or "").strip()
            try:
                established_date = resolve_date(established) if established else None
            except DateError:
                established_date = None
                log.record(
                    entity="models",
                    record_id=model_id,
                    field="established_date",
                    original_value=established,
                    corrected_value=None,
                    action=Action.FLAGGED,
                    reason="establishment date could not be parsed; left empty",
                    evidence=f"{path.name} line {line_number}",
                    confidence=Confidence.UNCERTAIN,
                )

            models[model_id] = Model(
                model_id=model_id,
                tissue=(row.get("Tissue") or "").strip(),
                diagnosis=(row.get("Diagnosis") or "").strip(),
                established_date=established_date,
                status=(row.get("Status") or "").strip(),
                raw_model_id=raw_id,
            )
    if not models:
        raise RunSheetError(f"{path}: model registry is empty")
    return models


def _canonicalise_field(
    *,
    raw: str,
    canonicaliser,
    entity: str,
    record_id: str,
    field_name: str,
    log: CorrectionLog,
) -> str:
    """Canonicalise one field, recording a correction when it changes."""
    canonical = canonicaliser(raw)
    if canonical != raw.strip():
        log.record(
            entity=entity,
            record_id=record_id,
            field=field_name,
            original_value=raw,
            corrected_value=canonical,
            action=Action.CANONICALISED,
            reason="reformatted to the documented identifier pattern",
            evidence=DATA_GUIDE,
            confidence=Confidence.CERTAIN,
        )
    return canonical


def _resolve_run_dates(
    *,
    row: dict[str, str],
    barcode: str,
    reader_read_date: date | None,
    log: CorrectionLog,
) -> tuple[date | None, date | None, date | None, list[str]]:
    """Resolve the three run dates, anchoring ambiguity on the instrument."""
    issues: list[str] = []
    raw_read = (row.get("Read") or "").strip()

    day_first: bool | None = None
    if raw_read and reader_read_date is not None:
        day_first = infer_day_first(raw_read, reader_read_date)
        if day_first is None and date_candidates(raw_read).is_ambiguous:
            issues.append(
                f"run sheet read date {raw_read!r} matches neither reading of the "
                f"reader timestamp {reader_read_date}"
            )

    resolved: dict[str, date | None] = {}
    for column in ("Seeded", "Treated", "Read"):
        raw = (row.get(column) or "").strip()
        if not raw:
            resolved[column] = None
            continue
        try:
            value = resolve_date(raw, day_first=day_first)
        except DateError as exc:
            resolved[column] = None
            issues.append(f"{column.lower()} date {raw!r} unresolved: {exc}")
            log.record(
                entity="plate_runs",
                record_id=barcode,
                field=f"{column.lower()}_date",
                original_value=raw,
                corrected_value=None,
                action=Action.FLAGGED,
                reason=str(exc),
                evidence="run_sheet.csv",
                confidence=Confidence.UNCERTAIN,
            )
            continue
        resolved[column] = value
        if raw != value.isoformat():
            convention = (
                "day first" if day_first else "month first" if day_first is False else "ISO"
            )
            log.record(
                entity="plate_runs",
                record_id=barcode,
                field=f"{column.lower()}_date",
                original_value=raw,
                corrected_value=value.isoformat(),
                action=Action.CANONICALISED,
                reason=(
                    f"date reformatted to ISO; {convention} convention established "
                    "from the plate reader's own read timestamp"
                ),
                evidence=(
                    f"reader read date {reader_read_date}"
                    if reader_read_date
                    else "unambiguous in source"
                ),
                confidence=Confidence.CERTAIN,
            )

    seeded, treated, read = resolved["Seeded"], resolved["Treated"], resolved["Read"]
    ordered = [d for d in (seeded, treated, read) if d is not None]
    if ordered != sorted(ordered):
        issues.append(
            f"dates are out of order: seeded {seeded}, treated {treated}, read {read}"
        )
    return seeded, treated, read, issues


def load_run_sheet(
    path: str | Path,
    *,
    models: dict[str, Model],
    annotations: AnnotationSet,
    reader_read_dates: dict[str, date] | None = None,
    log: CorrectionLog,
) -> RunSheet:
    """Load the run sheet, reconciling it against the registry and the notes.

    ``reader_read_dates`` maps a canonical plate barcode to the read date the
    instrument recorded, and is used to resolve ambiguous hand-written dates.
    """
    path = Path(path)
    reader_read_dates = reader_read_dates or {}
    no_data_plates = annotations.plates_with_no_data()

    runs: list[PlateRun] = []
    seen: set[str] = set()

    with path.open(newline="", encoding="utf-8-sig") as handle:
        for line_number, row in enumerate(csv.DictReader(handle), start=2):
            raw_barcode = (row.get("Plate Barcode") or "").strip()
            if not raw_barcode:
                continue
            try:
                barcode = _canonicalise_field(
                    raw=raw_barcode,
                    canonicaliser=canonical_plate_barcode,
                    entity="plate_runs",
                    record_id=canonical_plate_barcode(raw_barcode),
                    field_name="plate_barcode",
                    log=log,
                )
            except IdentifierError as exc:
                raise RunSheetError(f"{path.name} line {line_number}: {exc}") from exc

            if barcode in seen:
                raise RunSheetError(
                    f"{path.name} line {line_number}: duplicate plate barcode {barcode}"
                )
            seen.add(barcode)

            issues: list[str] = []

            # --- model, reconciled against the registry and the bench notes ---
            raw_model = (row.get("Model") or "").strip()
            try:
                model_id = _canonicalise_field(
                    raw=raw_model,
                    canonicaliser=canonical_model_id,
                    entity="plate_runs",
                    record_id=barcode,
                    field_name="model_id",
                    log=log,
                )
            except IdentifierError as exc:
                raise RunSheetError(f"{path.name} line {line_number}: {exc}") from exc

            for annotation in annotations.for_plate(barcode):
                if (
                    annotation.kind is AnnotationKind.CORRECT_FIELD
                    and annotation.field_name == "model_id"
                ):
                    if canonical_model_id(annotation.from_value) != model_id:
                        raise RunSheetError(
                            f"{annotation.id} expects model {annotation.from_value!r} on "
                            f"{barcode} but the run sheet says {model_id!r}; the "
                            "annotation is stale"
                        )
                    corrected = canonical_model_id(annotation.to_value)
                    log.record(
                        entity="plate_runs",
                        record_id=barcode,
                        field="model_id",
                        original_value=model_id,
                        corrected_value=corrected,
                        action=Action.INFERRED,
                        reason=annotation.reason,
                        evidence=annotation.evidence,
                        confidence=annotation.confidence,
                    )
                    model_id = corrected
                elif annotation.kind is AnnotationKind.FLAG_CONFLICT:
                    issues.append(f"{annotation.id}: {annotation.reason}")
                    log.record(
                        entity="plate_runs",
                        record_id=barcode,
                        field=annotation.field_name,
                        original_value=annotation.from_value,
                        corrected_value=None,
                        action=Action.FLAGGED,
                        reason=annotation.reason,
                        evidence=annotation.evidence,
                        confidence=annotation.confidence,
                    )

            if model_id not in models:
                issues.append(f"model {model_id} is not in the model registry")
                log.record(
                    entity="plate_runs",
                    record_id=barcode,
                    field="model_id",
                    original_value=model_id,
                    corrected_value=None,
                    action=Action.FLAGGED,
                    reason="model ID does not appear in model_registry.csv",
                    evidence="data/raw/model_registry.csv",
                    confidence=Confidence.UNCERTAIN,
                )

            # --- layout ---
            try:
                layout_id = _canonicalise_field(
                    raw=(row.get("Layout") or "").strip(),
                    canonicaliser=canonical_layout_id,
                    entity="plate_runs",
                    record_id=barcode,
                    field_name="layout_id",
                    log=log,
                )
            except Exception as exc:  # LayoutError
                raise RunSheetError(f"{path.name} line {line_number}: {exc}") from exc

            # --- dates ---
            seeded, treated, read, date_issues = _resolve_run_dates(
                row=row,
                barcode=barcode,
                reader_read_date=reader_read_dates.get(barcode),
                log=log,
            )
            issues.extend(date_issues)

            # --- operator ---
            raw_operator = (row.get("Operator") or "").strip()
            operator = (
                _canonicalise_field(
                    raw=raw_operator,
                    canonicaliser=canonical_operator,
                    entity="plate_runs",
                    record_id=barcode,
                    field_name="operator",
                    log=log,
                )
                if raw_operator
                else ""
            )

            expects_data = barcode not in no_data_plates
            if not expects_data:
                annotation = next(
                    a
                    for a in annotations.for_plate(barcode)
                    if a.kind is AnnotationKind.NO_DATA_EXPECTED
                )
                log.record(
                    entity="plate_runs",
                    record_id=barcode,
                    field="expects_data",
                    original_value="true",
                    corrected_value="false",
                    action=Action.FLAGGED,
                    reason=annotation.reason,
                    evidence=annotation.evidence,
                    confidence=annotation.confidence,
                )

            runs.append(
                PlateRun(
                    plate_barcode=barcode,
                    model_id=model_id,
                    layout_id=layout_id,
                    seeded_date=seeded,
                    treated_date=treated,
                    read_date=read,
                    operator=operator,
                    comments=(row.get("Comments") or "").strip(),
                    expects_data=expects_data,
                    issues=tuple(issues),
                )
            )

    if not runs:
        raise RunSheetError(f"{path}: run sheet is empty")
    return RunSheet(runs=runs, models=models)
