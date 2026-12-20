"""Join reader exports to layouts and normalise wells to percent viability.

This is where the corrections recorded elsewhere actually bite. For each plate
read, in order:

1. Map each exported grid position to its true plate well, applying the
   180-degree rotation where a bench note records one (BN-003).
2. Attach the layout's compound and concentration for that well.
3. Mark wells excluded by annotation (BN-004) or carrying a reader flag.
4. Compute plate QC from the surviving control wells.
5. Normalise surviving treatment wells to percent viability.

Normalisation uses both controls -- vehicle as 100%, positive as 0% -- as
documented in ``docs/data_guide.md``. Media-only wells (Layout B columns 12-13)
are reported as background but deliberately not subtracted: Layout A has no
media wells, so subtracting on B alone would make results from the two layouts
incomparable, which matters because trametinib, olaparib and fluorouracil appear
on both.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime

from pipeline.annotations import AnnotationKind, AnnotationSet, rotate_well_180
from pipeline.corrections import Action, Confidence, CorrectionLog
from pipeline.layouts import PlateLayout, WellSpec
from pipeline.qc import QCMetrics, assess, percent_viability
from pipeline.reader_export import PlateRead


@dataclass(frozen=True)
class WellResult:
    """One well of one plate read, joined to its layout and normalised."""

    plate_barcode: str
    model_id: str                # the organoid model screened in this well
    read_time: datetime | None
    well_id: str                 # true plate well, after any rotation
    source_well_id: str          # position as exported by the reader
    row: str
    column: int
    content_kind: str            # vehicle | positive | media_only | treatment
    compound: str
    compound_raw: str
    concentration_um: float | None
    dose_index: int | None
    replicate_block: int | None
    raw_value: float | None
    reader_flag: str | None
    excluded: bool
    exclusion_reason: str
    percent_viability: float | None = None

    @property
    def is_usable(self) -> bool:
        """Has a measurement and is not excluded."""
        return self.raw_value is not None and not self.excluded

    def as_row(self) -> dict[str, object]:
        return {
            "plate_barcode": self.plate_barcode,
            "model_id": self.model_id,
            "read_time": self.read_time,
            "well_id": self.well_id,
            "source_well_id": self.source_well_id,
            "row": self.row,
            "column": self.column,
            "content_kind": self.content_kind,
            "compound": self.compound,
            "compound_raw": self.compound_raw,
            "concentration_um": self.concentration_um,
            "dose_index": self.dose_index,
            "replicate_block": self.replicate_block,
            "raw_value": self.raw_value,
            "reader_flag": self.reader_flag,
            "excluded": self.excluded,
            "exclusion_reason": self.exclusion_reason,
            "percent_viability": self.percent_viability,
        }


@dataclass
class PlateResult:
    """A normalised plate read with its QC verdict."""

    plate_barcode: str
    read_time: datetime | None
    source_file: str
    layout_id: str
    model_id: str
    rotated: bool
    superseded: bool
    superseded_reason: str
    qc: QCMetrics
    wells: list[WellResult] = field(default_factory=list)

    @property
    def usable_treatment_wells(self) -> list[WellResult]:
        return [
            w
            for w in self.wells
            if w.content_kind == "treatment" and w.is_usable and w.percent_viability is not None
        ]

    def compounds(self) -> set[str]:
        return {w.compound for w in self.usable_treatment_wells}

    @property
    def contributes_to_results(self) -> bool:
        """Whether this read should feed dose-response fitting."""
        return not self.superseded and self.qc.passed


def _control_values(wells: list[WellResult], kind: str) -> list[float]:
    return [w.raw_value for w in wells if w.content_kind == kind and w.is_usable]  # type: ignore[misc]


def assemble_plate(
    read: PlateRead,
    *,
    layout: PlateLayout,
    model_id: str,
    annotations: AnnotationSet,
    log: CorrectionLog,
) -> PlateResult:
    """Join one plate read to its layout, normalise it, and assess QC."""
    barcode = read.plate_id_raw
    plate_annotations = annotations.for_plate(barcode)
    rotated = annotations.is_rotated(barcode)
    excluded_map = annotations.excluded_wells(barcode)

    if rotated:
        rotation = next(
            a for a in plate_annotations if a.kind is AnnotationKind.ROTATE_180
        )
        log.record(
            entity="plate_reads",
            record_id=barcode,
            field="well_mapping",
            original_value="as exported",
            corrected_value="rotated 180 degrees (A1 maps to P24)",
            action=Action.CANONICALISED,
            reason=rotation.reason,
            evidence=rotation.evidence,
            confidence=rotation.confidence,
        )

    # --- is this read superseded by a later one? ---
    superseded = False
    superseded_reason = ""
    for annotation in plate_annotations:
        if (
            annotation.kind is AnnotationKind.SUPERSEDE_READ
            and read.read_time is not None
            and annotation.superseded_read_time == read.read_time
        ):
            superseded = True
            superseded_reason = annotation.reason
            log.record(
                entity="plate_reads",
                record_id=f"{barcode}@{read.read_time.isoformat()}",
                field="status",
                original_value="active",
                corrected_value="superseded",
                action=Action.SUPERSEDED,
                reason=annotation.reason,
                evidence=annotation.evidence,
                confidence=annotation.confidence,
            )

    # --- build well records ---
    wells: list[WellResult] = []
    for reading in read.wells:
        source_well = reading.well_id
        well_id = rotate_well_180(source_well) if rotated else source_well
        spec: WellSpec = layout.wells[well_id]

        annotation = excluded_map.get(well_id)
        excluded = annotation is not None
        reason = ""
        if annotation is not None:
            reason = f"{annotation.id}: {annotation.reason}"
            log.record(
                entity="wells",
                record_id=f"{barcode}:{well_id}",
                field="excluded",
                original_value="false",
                corrected_value="true",
                action=Action.EXCLUDED,
                reason=annotation.reason,
                evidence=annotation.evidence,
                confidence=annotation.confidence,
            )
        elif reading.flag is not None:
            excluded = True
            reason = f"reader reported {reading.flag} for this well"
            log.record(
                entity="wells",
                record_id=f"{barcode}:{well_id}",
                field="excluded",
                original_value="false",
                corrected_value="true",
                action=Action.EXCLUDED,
                reason=f"reader wrote {reading.raw_token!r}; no measurement available",
                evidence=f"{read.source_file} plate {barcode}",
                confidence=Confidence.CERTAIN,
            )

        wells.append(
            WellResult(
                plate_barcode=barcode,
                model_id=model_id,
                read_time=read.read_time,
                well_id=well_id,
                source_well_id=source_well,
                row=spec.row,
                column=spec.column,
                content_kind=spec.content.kind,
                compound=spec.content.canonical_name,
                compound_raw=spec.content.raw_name,
                concentration_um=spec.concentration_um,
                dose_index=spec.dose_index,
                replicate_block=spec.block,
                raw_value=reading.value,
                reader_flag=reading.flag,
                excluded=excluded,
                exclusion_reason=reason,
            )
        )

    # --- QC from the surviving controls ---
    plate_failures: list[str] = []
    for annotation in plate_annotations:
        if annotation.kind is AnnotationKind.FLAG_PLATE:
            plate_failures.append(f"{annotation.id}: {annotation.reason}")

    qc = assess(
        vehicle=_control_values(wells, "vehicle"),
        positive=_control_values(wells, "positive"),
        media=_control_values(wells, "media_only"),
        excluded_wells=sum(1 for w in wells if w.excluded),
        flagged_wells=sum(1 for w in wells if w.reader_flag is not None),
        extra_failures=tuple(plate_failures),
    )

    # --- normalise ---
    # WellResult is frozen, so a normalised copy is made with dataclasses.replace
    # rather than mutating in place. Excluded and unmeasured wells keep
    # percent_viability = None: they are still reported, but carry no value.
    normalised: list[WellResult] = []
    for well in wells:
        value: float | None = None
        if (
            well.is_usable
            and qc.vehicle_mean is not None
            and qc.positive_mean is not None
        ):
            value = percent_viability(
                well.raw_value,  # type: ignore[arg-type]
                vehicle_mean=qc.vehicle_mean,
                positive_mean=qc.positive_mean,
            )
        normalised.append(replace(well, percent_viability=value))

    return PlateResult(
        plate_barcode=barcode,
        read_time=read.read_time,
        source_file=read.source_file,
        layout_id=layout.layout_id,
        model_id=model_id,
        rotated=rotated,
        superseded=superseded,
        superseded_reason=superseded_reason,
        qc=qc,
        wells=normalised,
    )
