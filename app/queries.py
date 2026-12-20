"""Read helpers against the pipeline database, with manual exclusions overlaid.

The app reads two databases: generated results from ``outputs/organoid.duckdb``
and manual entries from ``outputs/app_data.duckdb`` (see ``app/store.py`` for
why they are separate). Exclusions from the second are applied to rows from the
first at query time, so a figure reflects an exclusion the moment it is saved,
without waiting for a pipeline re-run.
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import pandas as pd

DEFAULT_DB = Path("outputs/organoid.duckdb")


class PipelineDatabaseMissing(FileNotFoundError):
    """Raised when the pipeline has not been run yet."""


def connect(path: str | Path = DEFAULT_DB) -> duckdb.DuckDBPyConnection:
    path = Path(path)
    if not path.exists():
        raise PipelineDatabaseMissing(
            f"{path} does not exist. Run the pipeline first:\n"
            f"    docker compose run --rm pipeline"
        )
    return duckdb.connect(str(path), read_only=True)


def plate_reads(connection) -> pd.DataFrame:
    return connection.execute(
        """
        SELECT r.plate_barcode, r.read_time, r.model_id, r.layout_id,
               r.chamber_temp_c, r.rotation_corrected, r.superseded,
               r.source_file, q.status AS qc_status
        FROM plate_reads r
        LEFT JOIN plate_qc q USING (plate_barcode, read_time)
        ORDER BY r.plate_barcode, r.read_time
        """
    ).fetchdf()


def qc_table(connection) -> pd.DataFrame:
    return connection.execute(
        """
        SELECT q.plate_barcode, q.read_time, r.model_id, r.layout_id,
               q.status, q.z_prime, q.vehicle_cv_percent, q.signal_window,
               q.vehicle_n, q.positive_n, q.excluded_wells, q.flagged_wells,
               r.rotation_corrected, r.superseded,
               q.failure_reasons, q.warnings
        FROM plate_qc q
        JOIN plate_reads r USING (plate_barcode, read_time)
        ORDER BY q.status, q.plate_barcode, q.read_time
        """
    ).fetchdf()


def results_table(connection) -> pd.DataFrame:
    return connection.execute(
        """
        SELECT model_id, compound, tissue, status,
               ic50_display, ic50_um, ic50_censored,
               emax_percent, auc, hill_slope, r_squared,
               n_concentrations, n_wells, min_concentration_um,
               max_concentration_um, plates, notes
        FROM results_with_model
        ORDER BY model_id, compound
        """
    ).fetchdf()


def plate_wells(
    connection, plate_barcode: str, read_time, *, manual_exclusions: set[str] | None = None,
    manual_reasons: dict[str, str] | None = None,
) -> pd.DataFrame:
    """Every well of one plate read, with manual exclusions overlaid."""
    frame = connection.execute(
        """
        SELECT well_id, row_letter, column_number, content_kind, compound,
               concentration_um, dose_index, replicate_block, raw_value,
               percent_viability, reader_flag, excluded, exclusion_reason,
               source_well_id
        FROM well_results
        WHERE plate_barcode = ? AND read_time = ?
        ORDER BY row_letter, column_number
        """,
        [plate_barcode, read_time],
    ).fetchdf()

    manual_exclusions = manual_exclusions or set()
    manual_reasons = manual_reasons or {}
    if manual_exclusions:
        mask = frame["well_id"].isin(manual_exclusions)
        frame.loc[mask, "excluded"] = True
        frame.loc[mask, "percent_viability"] = pd.NA
        frame.loc[mask, "exclusion_reason"] = frame.loc[mask, "well_id"].map(
            lambda w: f"Excluded in app: {manual_reasons.get(w, 'no reason recorded')}"
        )
    frame["excluded_in_app"] = frame["well_id"].isin(manual_exclusions)
    return frame


def dose_points(
    connection,
    model_id: str,
    compound: str,
    *,
    manual_exclusions_by_plate: dict[str, set[str]] | None = None,
) -> pd.DataFrame:
    """Per-concentration mean viability for one model x compound.

    Only wells from reads that passed QC and were not superseded contribute,
    matching what the pipeline used for its fit. Manual exclusions are removed
    before averaging, so the plotted points move when a technician excludes a
    well.
    """
    frame = connection.execute(
        """
        SELECT w.plate_barcode, w.well_id, w.concentration_um, w.percent_viability,
               w.replicate_block, w.dose_index
        FROM well_results w
        WHERE w.model_id = ? AND w.compound = ?
          AND w.content_kind = 'treatment'
          AND NOT w.excluded
          AND w.percent_viability IS NOT NULL
          AND NOT w.superseded
          AND w.plate_qc_status = 'pass'
        """,
        [model_id, compound],
    ).fetchdf()

    if frame.empty:
        return frame

    for barcode, wells in (manual_exclusions_by_plate or {}).items():
        if wells:
            frame = frame[
                ~((frame["plate_barcode"] == barcode) & (frame["well_id"].isin(wells)))
            ]
    if frame.empty:
        return frame

    grouped = (
        frame.groupby("concentration_um", as_index=False)
        .agg(
            mean_viability=("percent_viability", "mean"),
            sd_viability=("percent_viability", "std"),
            n_wells=("percent_viability", "size"),
        )
        .sort_values("concentration_um")
    )
    return grouped


def available_models(connection) -> list[str]:
    return [
        r[0]
        for r in connection.execute(
            "SELECT DISTINCT model_id FROM dose_response ORDER BY model_id"
        ).fetchall()
    ]


def compounds_for_model(connection, model_id: str) -> list[str]:
    return [
        r[0]
        for r in connection.execute(
            "SELECT DISTINCT compound FROM dose_response WHERE model_id = ? "
            "ORDER BY compound",
            [model_id],
        ).fetchall()
    ]


def fit_for(connection, model_id: str, compound: str) -> dict | None:
    row = connection.execute(
        "SELECT * FROM dose_response WHERE model_id = ? AND compound = ?",
        [model_id, compound],
    ).fetchdf()
    return None if row.empty else row.iloc[0].to_dict()


def corrections(connection, *, needing_review_only: bool = False) -> pd.DataFrame:
    table = "corrections_needing_review" if needing_review_only else "corrections"
    return connection.execute(
        f"SELECT record_id, field, original_value, corrected_value, action, "
        f"confidence, reason, evidence FROM {table} ORDER BY record_id, field"
    ).fetchdf()


def annotations(connection) -> pd.DataFrame:
    return connection.execute(
        "SELECT annotation_id, kind, plate_barcode, model_id, confidence, "
        "reason, source_entry, source_quote, corroboration "
        "FROM annotations ORDER BY annotation_id"
    ).fetchdf()


def known_models(connection) -> set[str]:
    return {r[0] for r in connection.execute("SELECT model_id FROM models").fetchall()}


def known_layouts(connection) -> set[str]:
    return {r[0] for r in connection.execute("SELECT layout_id FROM layouts").fetchall()}


def known_barcodes(connection) -> set[str]:
    return {
        r[0] for r in connection.execute("SELECT plate_barcode FROM plate_runs").fetchall()
    }
