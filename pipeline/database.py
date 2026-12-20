"""Create the DuckDB database and load the curated tables.

The schema lives in ``pipeline/schema.sql`` so it can be read without reading
Python. This module is only the loader: it builds the file from scratch on each
run, because the pipeline is required to be re-runnable from raw files with a
single command and an incrementally-updated database would make "re-runnable"
mean something weaker.

Inserts are parameterised and batched. Nothing here interpolates values into
SQL text.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Sequence

import duckdb

from pipeline.annotations import AnnotationSet
from pipeline.corrections import CorrectionLog
from pipeline.curves import DoseResponseFit
from pipeline.layouts import PlateLayout
from pipeline.normalise import PlateResult
from pipeline.run_sheet import RunSheet

SCHEMA_PATH = Path(__file__).with_name("schema.sql")


class DatabaseError(RuntimeError):
    """Raised when the database cannot be built."""


@dataclass
class LoadCounts:
    """How many rows reached each table, for logging and the run record."""

    models: int = 0
    layouts: int = 0
    layout_wells: int = 0
    plate_runs: int = 0
    plate_reads: int = 0
    plate_qc: int = 0
    wells: int = 0
    dose_response: int = 0
    corrections: int = 0
    annotations: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "models": self.models,
            "layouts": self.layouts,
            "layout_wells": self.layout_wells,
            "plate_runs": self.plate_runs,
            "plate_reads": self.plate_reads,
            "plate_qc": self.plate_qc,
            "wells": self.wells,
            "dose_response": self.dose_response,
            "corrections": self.corrections,
            "annotations": self.annotations,
        }


def create_database(path: str | Path, *, overwrite: bool = True) -> duckdb.DuckDBPyConnection:
    """Create a fresh database file with the schema applied."""
    path = Path(path)
    if path.exists():
        if not overwrite:
            raise DatabaseError(f"{path} already exists and overwrite is disabled")
        path.unlink()
    path.parent.mkdir(parents=True, exist_ok=True)

    connection = duckdb.connect(str(path))
    connection.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
    return connection


def _insert(
    connection: duckdb.DuckDBPyConnection,
    table: str,
    columns: Sequence[str],
    rows: Iterable[Sequence[object]],
) -> int:
    """Parameterised batch insert. Returns the number of rows written."""
    batch = list(rows)
    if not batch:
        return 0
    placeholders = ", ".join("?" for _ in columns)
    column_list = ", ".join(columns)
    connection.executemany(
        f"INSERT INTO {table} ({column_list}) VALUES ({placeholders})", batch
    )
    return len(batch)


def load_models(connection, run_sheet: RunSheet) -> int:
    return _insert(
        connection,
        "models",
        ("model_id", "tissue", "diagnosis", "established_date", "status", "raw_model_id"),
        (
            (m.model_id, m.tissue, m.diagnosis, m.established_date, m.status, m.raw_model_id)
            for m in run_sheet.models.values()
        ),
    )


def load_layouts(connection, layouts: dict[str, PlateLayout]) -> tuple[int, int]:
    layout_rows = [
        (
            layout.layout_id,
            layout.revision,
            layout.ascending,
            layout.dose_direction,
            " | ".join(layout.notes),
        )
        for layout in layouts.values()
    ]
    written = _insert(
        connection,
        "layouts",
        ("layout_id", "revision", "dose_ascending", "dose_direction", "notes"),
        layout_rows,
    )

    well_rows = [
        (
            layout.layout_id,
            spec.well_id,
            spec.row,
            spec.column,
            spec.content.kind,
            spec.content.canonical_name,
            spec.content.raw_name,
            spec.concentration_um,
            spec.dose_index,
            spec.block,
        )
        for layout in layouts.values()
        for spec in layout.wells.values()
    ]
    wells_written = _insert(
        connection,
        "layout_wells",
        (
            "layout_id", "well_id", "row_letter", "column_number", "content_kind",
            "compound", "compound_raw", "concentration_um", "dose_index",
            "replicate_block",
        ),
        well_rows,
    )
    return written, wells_written


def load_plate_runs(connection, run_sheet: RunSheet) -> int:
    return _insert(
        connection,
        "plate_runs",
        (
            "plate_barcode", "model_id", "layout_id", "seeded_date", "treated_date",
            "read_date", "operator", "comments", "expects_data", "issues",
        ),
        (
            (
                run.plate_barcode, run.model_id, run.layout_id, run.seeded_date,
                run.treated_date, run.read_date, run.operator, run.comments,
                run.expects_data, "; ".join(run.issues),
            )
            for run in run_sheet
        ),
    )


def load_plate_results(
    connection, results: list[PlateResult], reads_by_key: dict[tuple[str, datetime], object]
) -> tuple[int, int, int]:
    """Load plate reads, their QC rows, and every well."""
    read_rows = []
    qc_rows = []
    well_rows = []

    for result in results:
        source = reads_by_key.get((result.plate_barcode, result.read_time))
        read_rows.append(
            (
                result.plate_barcode,
                result.read_time,
                result.source_file,
                result.layout_id,
                result.model_id,
                getattr(source, "protocol", None),
                getattr(source, "integration_time_s", None),
                getattr(source, "gain", None),
                getattr(source, "chamber_temp_c", None),
                getattr(source, "units", None),
                getattr(source, "instrument_serial", None),
                getattr(source, "software_version", None),
                getattr(source, "session_operator", None),
                result.rotated,
                result.superseded,
                result.superseded_reason,
            )
        )
        qc = result.qc.as_row()
        qc_rows.append(
            (
                result.plate_barcode, result.read_time, qc["vehicle_n"], qc["positive_n"],
                qc["vehicle_mean"], qc["vehicle_sd"], qc["vehicle_cv_percent"],
                qc["positive_mean"], qc["positive_sd"], qc["z_prime"],
                qc["signal_window"], qc["media_mean"], qc["excluded_wells"],
                qc["flagged_wells"], qc["status"], qc["failure_reasons"], qc["warnings"],
            )
        )
        for well in result.wells:
            well_rows.append(
                (
                    well.plate_barcode, well.read_time, well.well_id, well.source_well_id,
                    well.raw_value, well.reader_flag, well.excluded,
                    well.exclusion_reason, well.percent_viability,
                )
            )

    reads = _insert(
        connection,
        "plate_reads",
        (
            "plate_barcode", "read_time", "source_file", "layout_id", "model_id",
            "protocol", "integration_time_s", "gain", "chamber_temp_c", "units",
            "instrument_serial", "software_version", "session_operator",
            "rotation_corrected", "superseded", "superseded_reason",
        ),
        read_rows,
    )
    qc_written = _insert(
        connection,
        "plate_qc",
        (
            "plate_barcode", "read_time", "vehicle_n", "positive_n", "vehicle_mean",
            "vehicle_sd", "vehicle_cv_percent", "positive_mean", "positive_sd",
            "z_prime", "signal_window", "media_mean", "excluded_wells",
            "flagged_wells", "status", "failure_reasons", "warnings",
        ),
        qc_rows,
    )
    wells_written = _insert(
        connection,
        "wells",
        (
            "plate_barcode", "read_time", "well_id", "source_well_id", "raw_value",
            "reader_flag", "excluded", "exclusion_reason", "percent_viability",
        ),
        well_rows,
    )
    return reads, qc_written, wells_written


def load_dose_response(connection, fits: list[DoseResponseFit]) -> int:
    columns = (
        "model_id", "compound", "status", "n_concentrations", "n_wells",
        "min_concentration_um", "max_concentration_um", "ic50_um", "ic50_censored",
        "ic50_bound", "ic50_display", "emax_percent", "auc", "hill_slope",
        "fit_top", "fit_bottom", "r_squared", "plates", "notes",
    )
    return _insert(
        connection,
        "dose_response",
        columns,
        ([fit.as_row()[c] for c in columns] for fit in fits),
    )


def load_corrections(connection, log: CorrectionLog) -> int:
    return _insert(
        connection,
        "corrections",
        (
            "correction_id", "entity", "record_id", "field", "original_value",
            "corrected_value", "action", "reason", "evidence", "confidence",
            "detected_at",
        ),
        (
            (
                index, c.entity, c.record_id, c.field, c.original_value,
                c.corrected_value, str(c.action), c.reason, c.evidence,
                str(c.confidence), c.detected_at,
            )
            for index, c in enumerate(log, start=1)
        ),
    )


def load_annotations_table(connection, annotations: AnnotationSet) -> int:
    return _insert(
        connection,
        "annotations",
        (
            "annotation_id", "kind", "plate_barcode", "model_id", "scope", "field",
            "from_value", "to_value", "reason", "source_file", "source_entry",
            "source_quote", "corroboration", "confidence",
        ),
        (
            (
                a.id, str(a.kind), a.plate or None, a.model or None, a.scope,
                a.field_name or None, a.from_value or None, a.to_value or None,
                a.reason, a.source_file, a.source_entry, a.source_quote,
                a.corroboration or None, str(a.confidence),
            )
            for a in annotations
        ),
    )


def record_pipeline_run(
    connection,
    *,
    run_id: str,
    started_at: datetime,
    raw_data_dir: str,
    packet_id: str | None,
    counts: LoadCounts,
    needs_review: int,
) -> None:
    connection.execute(
        """
        INSERT INTO pipeline_runs (
            run_id, started_at, finished_at, raw_data_dir, packet_id,
            plate_reads, wells_loaded, results, corrections, needs_review
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            run_id,
            started_at,
            datetime.now(timezone.utc).replace(tzinfo=None),
            raw_data_dir,
            packet_id,
            counts.plate_reads,
            counts.wells,
            counts.dose_response,
            counts.corrections,
            needs_review,
        ],
    )
