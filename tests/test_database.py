"""Tests for the DuckDB schema, the loader, and the pipeline end to end.

The integration tests run the real pipeline over the committed ``data/raw``
files into a temporary database, which is the closest thing to what the
reviewers will do with ``docker compose run --rm pipeline``.
"""
from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

from pipeline import database
from pipeline.run import run_pipeline

REPO_ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = REPO_ROOT / "data" / "raw"
ANNOTATIONS = REPO_ROOT / "annotations" / "bench_notes.toml"

EXPECTED_TABLES = {
    "models", "layouts", "layout_wells", "plate_runs", "plate_reads",
    "plate_qc", "wells", "dose_response", "corrections", "annotations",
    "pipeline_runs",
}
EXPECTED_VIEWS = {"well_results", "results_with_model", "corrections_needing_review"}


class TestSchema:
    def test_schema_applies_cleanly(self, tmp_path):
        connection = database.create_database(tmp_path / "test.duckdb")
        try:
            names = {
                row[0]
                for row in connection.execute(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = 'main'"
                ).fetchall()
            }
        finally:
            connection.close()
        assert EXPECTED_TABLES <= names
        assert EXPECTED_VIEWS <= names

    def test_at_least_four_tables_as_the_brief_requires(self, tmp_path):
        connection = database.create_database(tmp_path / "test.duckdb")
        try:
            count = connection.execute(
                "SELECT count(*) FROM information_schema.tables "
                "WHERE table_schema = 'main' AND table_type = 'BASE TABLE'"
            ).fetchone()[0]
        finally:
            connection.close()
        assert count >= 4

    def test_the_wells_table_does_not_duplicate_layout_facts(self, tmp_path):
        """Compound and concentration are facts about the layout, not the read.

        Storing them on every well of every read would let the two drift apart.
        """
        connection = database.create_database(tmp_path / "test.duckdb")
        try:
            columns = {
                row[0]
                for row in connection.execute(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'wells'"
                ).fetchall()
            }
        finally:
            connection.close()
        assert "compound" not in columns
        assert "concentration_um" not in columns

    def test_rerunning_replaces_the_database(self, tmp_path):
        path = tmp_path / "test.duckdb"
        first = database.create_database(path)
        first.execute("INSERT INTO models (model_id) VALUES ('ORG-LU-014')")
        first.close()

        second = database.create_database(path)
        try:
            assert second.execute("SELECT count(*) FROM models").fetchone()[0] == 0
        finally:
            second.close()

    def test_overwrite_can_be_refused(self, tmp_path):
        path = tmp_path / "test.duckdb"
        database.create_database(path).close()
        with pytest.raises(database.DatabaseError, match="already exists"):
            database.create_database(path, overwrite=False)


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """Run the whole pipeline once over the committed raw data."""
    workdir = tmp_path_factory.mktemp("pipeline")
    db_path = workdir / "organoid.duckdb"
    counts = run_pipeline(
        raw_dir=RAW_DIR,
        db_path=db_path,
        annotations_path=ANNOTATIONS,
        log_dir=workdir / "logs",
    )
    connection = duckdb.connect(str(db_path), read_only=True)
    yield counts, connection, workdir
    connection.close()


class TestEndToEnd:
    def test_the_pipeline_runs_and_writes_a_database(self, built):
        counts, connection, _ = built
        assert counts.plate_reads == 7
        assert counts.wells == 7 * 384
        assert counts.dose_response > 0

    def test_structured_logs_are_written_as_json_lines(self, built):
        import json

        _, _, workdir = built
        files = list((workdir / "logs").glob("pipeline_*.jsonl"))
        assert files, "a run must leave a log file"
        lines = files[0].read_text(encoding="utf-8").strip().splitlines()
        assert lines
        for line in lines:
            record = json.loads(line)  # every line must be valid JSON
            assert {"ts", "level", "message"} <= set(record)
        steps = {json.loads(line).get("step") for line in lines}
        assert {"reader", "layouts", "run_sheet", "qc", "fit", "database"} <= steps

    def test_every_well_row_joins_to_a_layout_well(self, built):
        """A well with no layout meaning would silently vanish from the view."""
        _, connection, _ = built
        assert (
            connection.execute("SELECT count(*) FROM wells").fetchone()[0]
            == connection.execute("SELECT count(*) FROM well_results").fetchone()[0]
        )

    def test_no_orphan_plate_reads(self, built):
        _, connection, _ = built
        orphans = connection.execute(
            "SELECT count(*) FROM plate_reads r "
            "LEFT JOIN plate_runs p USING (plate_barcode) WHERE p.plate_barcode IS NULL"
        ).fetchone()[0]
        assert orphans == 0

    def test_every_plate_read_has_a_qc_row(self, built):
        _, connection, _ = built
        missing = connection.execute(
            "SELECT count(*) FROM plate_reads r "
            "LEFT JOIN plate_qc q USING (plate_barcode, read_time) WHERE q.status IS NULL"
        ).fetchone()[0]
        assert missing == 0

    def test_the_duplicate_read_is_kept_with_one_superseded(self, built):
        _, connection, _ = built
        rows = connection.execute(
            "SELECT superseded FROM plate_reads WHERE plate_barcode = 'MC384-10236' "
            "ORDER BY read_time"
        ).fetchall()
        assert [r[0] for r in rows] == [True, False]

    def test_the_rotation_is_auditable_from_the_database(self, built):
        """True well A1 must record that it came from grid position P24."""
        _, connection, _ = built
        source = connection.execute(
            "SELECT source_well_id FROM wells "
            "WHERE plate_barcode = 'MC384-10235' AND well_id = 'A1'"
        ).fetchone()[0]
        assert source == "P24"

    def test_unrotated_plates_keep_identical_well_ids(self, built):
        _, connection, _ = built
        mismatched = connection.execute(
            "SELECT count(*) FROM wells WHERE plate_barcode = 'MC384-10233' "
            "AND well_id <> source_well_id"
        ).fetchone()[0]
        assert mismatched == 0

    def test_excluded_wells_have_no_viability_and_carry_a_reason(self, built):
        _, connection, _ = built
        bad = connection.execute(
            "SELECT count(*) FROM wells WHERE excluded "
            "AND (percent_viability IS NOT NULL OR exclusion_reason IS NULL "
            "OR exclusion_reason = '')"
        ).fetchone()[0]
        assert bad == 0

    def test_row_p_of_10234_is_excluded_in_the_database(self, built):
        _, connection, _ = built
        count = connection.execute(
            "SELECT count(*) FROM well_results "
            "WHERE plate_barcode = 'MC384-10234' AND row_letter = 'P' AND excluded"
        ).fetchone()[0]
        assert count == 24

    def test_every_correction_cites_evidence(self, built):
        _, connection, _ = built
        uncited = connection.execute(
            "SELECT count(*) FROM corrections WHERE evidence IS NULL OR evidence = ''"
        ).fetchone()[0]
        assert uncited == 0

    def test_inferred_corrections_are_never_marked_certain(self, built):
        """An inference is a judgement call and must invite review."""
        _, connection, _ = built
        wrong = connection.execute(
            "SELECT count(*) FROM corrections WHERE action = 'inferred' "
            "AND confidence = 'certain'"
        ).fetchone()[0]
        assert wrong == 0

    def test_the_model_id_fix_is_traceable_to_a_quoted_note(self, built):
        _, connection, _ = built
        row = connection.execute(
            "SELECT original_value, corrected_value, evidence FROM corrections "
            "WHERE record_id = 'MC384-10238' AND field = 'model_id' AND action = 'inferred'"
        ).fetchone()
        assert row[0] == "ORG-OV-091" and row[1] == "ORG-OV-019"
        assert "BN-001" in row[2] and "bench_notes.md" in row[2]

    def test_annotations_are_queryable_with_their_quotes(self, built):
        _, connection, _ = built
        quote = connection.execute(
            "SELECT source_quote FROM annotations WHERE annotation_id = 'BN-003'"
        ).fetchone()[0]
        assert "rotated" in quote

    def test_a_censored_ic50_is_never_presented_as_a_point_estimate(self, built):
        _, connection, _ = built
        bad = connection.execute(
            "SELECT count(*) FROM dose_response WHERE ic50_censored "
            "AND (ic50_bound IS NULL OR ic50_bound = '')"
        ).fetchone()[0]
        assert bad == 0

    def test_results_without_an_ic50_explain_why(self, built):
        _, connection, _ = built
        silent = connection.execute(
            "SELECT count(*) FROM dose_response WHERE ic50_um IS NULL "
            "AND (notes IS NULL OR notes = '')"
        ).fetchone()[0]
        assert silent == 0

    def test_failing_plates_do_not_contribute_results(self, built):
        """MC384-10237 fails QC, so ORG-BR-045 must have no results at all."""
        _, connection, _ = built
        count = connection.execute(
            "SELECT count(*) FROM dose_response WHERE model_id = 'ORG-BR-045'"
        ).fetchone()[0]
        assert count == 0

    def test_the_genotype_matched_responses_hold(self, built):
        """Biological sanity: these would break if any stage were wrong."""
        _, connection, _ = built
        lookup = {
            (m, c): (status, ic50)
            for m, c, status, ic50 in connection.execute(
                "SELECT model_id, compound, status, ic50_um FROM dose_response"
            ).fetchall()
        }
        # KRAS G12C model responds to sotorasib
        assert lookup[("ORG-LU-014", "sotorasib")][0] == "fitted"
        assert lookup[("ORG-LU-014", "sotorasib")][1] < 1.0
        # EGFR L858R model responds to osimertinib
        assert lookup[("ORG-LU-022", "osimertinib")][1] < 1.0
        # a non-G12C model does not respond to sotorasib
        assert lookup[("ORG-LU-022", "sotorasib")][0] == "censored"
        # the BRCA1 model responds to olaparib and the others do not
        assert lookup[("ORG-OV-019", "olaparib")][0] == "fitted"
        assert lookup[("ORG-PA-007", "olaparib")][0] == "censored"

    def test_the_run_is_recorded_with_the_packet_id(self, built):
        _, connection, _ = built
        row = connection.execute(
            "SELECT packet_id, plate_reads, wells_loaded FROM pipeline_runs"
        ).fetchone()
        assert row[0], "the packet ID identifies which data copy was processed"
        assert row[1] == 7 and row[2] == 7 * 384
