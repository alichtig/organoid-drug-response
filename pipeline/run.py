"""Pipeline entry point: raw files -> curated tables -> DuckDB.

Run with ``python -m pipeline.run`` or, in the container,
``docker compose run --rm pipeline``.

The stages run in a fixed order, and the order is load-bearing rather than
incidental:

1. **annotations** -- the transcribed bench notes, first, because later stages
   consult them.
2. **layouts** -- parsed before any read, since a read is meaningless without
   the well map.
3. **reader exports** -- needed before the run sheet, because the instrument's
   own read timestamps are what resolve the run sheet's ambiguous dates.
4. **run sheet and registry** -- reconciled against both.
5. **assembly, normalisation and QC** -- per plate read.
6. **curve fitting** -- over the reads that pass QC and are not superseded.
7. **database** -- written last, in one pass, from a fresh file.
"""

from __future__ import annotations

import argparse
import logging
import sys
import uuid
from datetime import date, datetime, timezone
from pathlib import Path

from pipeline import database, logging_setup
from pipeline.annotations import DEFAULT_ANNOTATIONS_PATH, load_annotations
from pipeline.corrections import CorrectionLog
from pipeline.curves import collate_dose_points, fit_dose_response
from pipeline.layouts import parse_layouts
from pipeline.logging_setup import event, warn
from pipeline.normalise import assemble_plate
from pipeline.reader_export import parse_reader_exports
from pipeline.run_sheet import load_model_registry, load_run_sheet

DEFAULT_RAW_DIR = Path("data/raw")
DEFAULT_DB_PATH = Path("outputs/organoid.duckdb")
DEFAULT_LOG_DIR = Path("logs")


def _packet_id(raw_dir: Path) -> str | None:
    candidate = raw_dir.parent / "PACKET_ID"
    return candidate.read_text(encoding="utf-8").strip() if candidate.exists() else None


def run_pipeline(
    *,
    raw_dir: Path = DEFAULT_RAW_DIR,
    db_path: Path = DEFAULT_DB_PATH,
    annotations_path: Path = DEFAULT_ANNOTATIONS_PATH,
    log_dir: Path = DEFAULT_LOG_DIR,
    verbose: bool = False,
) -> database.LoadCounts:
    """Run every stage and write the database. Returns the row counts loaded."""
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]
    started_at = datetime.now(timezone.utc).replace(tzinfo=None)
    logging_setup.configure(
        log_dir=log_dir, run_id=run_id, level=logging.DEBUG if verbose else logging.INFO
    )
    log = CorrectionLog()

    event("start", "pipeline run starting", run_id=run_id, raw_dir=str(raw_dir),
          database=str(db_path))

    # --- 1. annotations -----------------------------------------------------
    annotations = load_annotations(annotations_path)
    event("annotations", "loaded bench-note annotations",
          file=str(annotations_path), count=len(annotations),
          actionable=len(annotations.actionable()))

    # --- 2. layouts ---------------------------------------------------------
    layout_path = raw_dir / "plate_layouts.xlsx"
    layouts = parse_layouts(layout_path)
    for layout in layouts.values():
        event("layouts", "parsed layout", file=layout_path.name,
              layout=layout.layout_id, revision=layout.revision,
              wells=len(layout.wells), dose_direction=layout.dose_direction,
              compounds=len(layout.compounds()))
        for disagreement in layout.map_disagreements:
            warn("layouts", "plate map disagrees with the specification table",
                 layout=layout.layout_id, detail=disagreement)

    # --- 3. reader exports --------------------------------------------------
    export_dir = raw_dir / "reader_exports"
    reads = parse_reader_exports(export_dir)
    reader_dates: dict[str, date] = {}
    for read in reads:
        event("reader", "parsed plate read", file=read.source_file,
              plate=read.plate_id_raw, read_time=read.read_time,
              wells_in=len(read.wells), flagged=len(read.flagged_wells),
              chamber_temp_c=read.chamber_temp_c)
        if read.read_time is not None:
            current = reader_dates.get(read.plate_id_raw)
            day = read.read_time.date()
            reader_dates[read.plate_id_raw] = max(current, day) if current else day
    event("reader", "finished reader exports", files=len(set(r.source_file for r in reads)),
          plate_reads=len(reads), wells_out=sum(len(r.wells) for r in reads))

    # --- 4. run sheet and registry -----------------------------------------
    models = load_model_registry(raw_dir / "model_registry.csv", log)
    event("registry", "loaded model registry", file="model_registry.csv", models=len(models))

    run_sheet = load_run_sheet(
        raw_dir / "run_sheet.csv",
        models=models,
        annotations=annotations,
        reader_read_dates=reader_dates,
        log=log,
    )
    event("run_sheet", "loaded run sheet", file="run_sheet.csv", rows_in=len(run_sheet),
          expecting_data=len(run_sheet.expecting_data()))
    for run in run_sheet:
        for issue in run.issues:
            warn("run_sheet", "unresolved discrepancy", plate=run.plate_barcode, detail=issue)
    if run_sheet.unscreened_models():
        warn("run_sheet", "registry models not screened in this batch",
             models=sorted(run_sheet.unscreened_models()))

    # --- 5. assembly, normalisation and QC ---------------------------------
    runs_by_barcode = {run.plate_barcode: run for run in run_sheet}
    results = []
    for read in reads:
        run = runs_by_barcode.get(read.plate_id_raw)
        if run is None:
            warn("normalise", "reader export has no run sheet row; skipped",
                 plate=read.plate_id_raw, file=read.source_file)
            continue
        result = assemble_plate(
            read,
            layout=layouts[run.layout_id],
            model_id=run.model_id,
            annotations=annotations,
            log=log,
        )
        results.append(result)
        event("qc", "assessed plate", plate=result.plate_barcode,
              read_time=result.read_time, model=result.model_id,
              layout=result.layout_id, status=str(result.qc.status),
              z_prime=result.qc.z_prime, vehicle_cv=result.qc.vehicle_cv_percent,
              excluded=result.qc.excluded_wells, rotated=result.rotated,
              superseded=result.superseded,
              contributes=result.contributes_to_results)
        for reason in result.qc.failures:
            warn("qc", "plate failed QC", plate=result.plate_barcode,
                 read_time=result.read_time, reason=reason)

    for barcode in run_sheet.plates_expecting_data_without_reads(results):
        warn("normalise", "run sheet expects data but no reader export was found",
             plate=barcode)

    # --- 6. curve fitting ---------------------------------------------------
    contributing = [r for r in results if r.contributes_to_results]
    wells = [w for r in contributing for w in r.wells]
    event("fit", "collating dose points",
          plate_reads_used=len(contributing),
          plate_reads_excluded=len(results) - len(contributing),
          wells_in=len(wells))

    fits = [
        fit_dose_response(model_id=model, compound=compound, points=points,
                          plates=tuple(sorted(plates)))
        for (model, compound), (points, plates) in sorted(collate_dose_points(wells).items())
    ]
    for fit in fits:
        event("fit", "fitted dose response", model=fit.model_id, compound=fit.compound,
              status=str(fit.status), ic50=fit.ic50_display, emax=fit.emax_percent,
              auc=fit.auc, r_squared=fit.r_squared, concentrations=fit.n_concentrations)
        for note in fit.notes:
            warn("fit", "summary caveat", model=fit.model_id, compound=fit.compound,
                 detail=note)
    event("fit", "finished fitting", results_out=len(fits))

    # --- 7. database --------------------------------------------------------
    connection = database.create_database(db_path)
    counts = database.LoadCounts()
    try:
        counts.models = database.load_models(connection, run_sheet)
        counts.layouts, counts.layout_wells = database.load_layouts(connection, layouts)
        counts.plate_runs = database.load_plate_runs(connection, run_sheet)
        reads_by_key = {(r.plate_id_raw, r.read_time): r for r in reads}
        counts.plate_reads, counts.plate_qc, counts.wells = database.load_plate_results(
            connection, results, reads_by_key
        )
        counts.dose_response = database.load_dose_response(connection, fits)
        counts.annotations = database.load_annotations_table(connection, annotations)
        counts.corrections = database.load_corrections(connection, log)
        database.record_pipeline_run(
            connection,
            run_id=run_id,
            started_at=started_at,
            raw_data_dir=str(raw_dir),
            packet_id=_packet_id(raw_dir),
            counts=counts,
            needs_review=len(log.needs_review()),
        )
    finally:
        connection.close()

    event("database", "wrote curated tables", database=str(db_path), **counts.as_dict())
    event("corrections", "correction summary", total=len(log),
          needs_review=len(log.needs_review()), **log.summary())
    # Corrections needing review are grouped before being logged. Row P of
    # MC384-10234 alone produces 24 identical entries, and 24 copies of one
    # warning is how a reader learns to skip warnings.
    review_groups: dict[tuple[str, str, str, str], list[str]] = {}
    for correction in log.needs_review():
        key = (
            correction.field,
            str(correction.action),
            str(correction.confidence),
            correction.evidence,
        )
        review_groups.setdefault(key, []).append(correction.record_id)
    for (field, action, confidence, evidence), records in review_groups.items():
        warn("corrections", "correction needs human review",
             field=field, action=action, confidence=confidence, evidence=evidence,
             records_affected=len(records),
             records=records if len(records) <= 5 else records[:5] + ["..."])
    event("done", "pipeline run complete", run_id=run_id,
          database=str(db_path), results=counts.dose_response)
    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--raw-dir", type=Path, default=DEFAULT_RAW_DIR,
                        help="directory holding the raw inputs")
    parser.add_argument("--database", type=Path, default=DEFAULT_DB_PATH,
                        help="DuckDB file to write")
    parser.add_argument("--annotations", type=Path, default=DEFAULT_ANNOTATIONS_PATH,
                        help="bench-note annotations file")
    parser.add_argument("--log-dir", type=Path, default=DEFAULT_LOG_DIR,
                        help="directory for structured logs")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug-level console output")
    args = parser.parse_args(argv)

    try:
        run_pipeline(
            raw_dir=args.raw_dir,
            db_path=args.database,
            annotations_path=args.annotations,
            log_dir=args.log_dir,
            verbose=args.verbose,
        )
    except Exception as exc:  # noqa: BLE001 - top level: report and exit non-zero
        logging_setup.error("fatal", f"pipeline failed: {exc}", error_type=type(exc).__name__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
