"""Tests for the Challenge 2 queries.

These run against the committed packet database and assert the findings the
queries are supposed to surface, so a regression in a query shows up as a test
failure rather than as a quietly different CSV.
"""
from __future__ import annotations

import csv
from pathlib import Path

import duckdb
import pytest

from sql.run_queries import discover_queries, main, run_query

REPO_ROOT = Path(__file__).resolve().parent.parent
GENOMICS_DB = REPO_ROOT / "data" / "genomics.duckdb"
QUERY_DIR = REPO_ROOT / "sql"


@pytest.fixture(scope="module")
def connection():
    con = duckdb.connect(str(GENOMICS_DB), read_only=True)
    yield con
    con.close()


def result_of(connection, name: str) -> list[dict]:
    sql = (QUERY_DIR / name).read_text(encoding="utf-8")
    cursor = connection.execute(sql)
    columns = [d[0] for d in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


class TestRunner:
    def test_all_four_queries_are_present(self):
        names = [p.name for p in discover_queries(QUERY_DIR)]
        assert names == ["q1.sql", "q2.sql", "q3.sql", "q4.sql"]

    def test_queries_are_discovered_in_numeric_not_lexicographic_order(self, tmp_path):
        """q10 must sort after q9, not after q1."""
        for name in ("q1.sql", "q2.sql", "q10.sql"):
            (tmp_path / name).write_text("SELECT 1;", encoding="utf-8")
        assert [p.name for p in discover_queries(tmp_path)] == ["q1.sql", "q2.sql", "q10.sql"]

    def test_the_runner_writes_a_csv_with_a_header(self, tmp_path, connection):
        output = tmp_path / "q1.csv"
        rows = run_query(connection, QUERY_DIR / "q1.sql", output)
        with output.open(encoding="utf-8") as handle:
            header = next(csv.reader(handle))
        assert "model_id" in header and "compound" in header
        assert rows > 0

    def test_an_empty_query_file_is_rejected(self, tmp_path, connection):
        empty = tmp_path / "q9.sql"
        empty.write_text("   \n", encoding="utf-8")
        with pytest.raises(Exception, match="empty"):
            run_query(connection, empty, tmp_path / "out.csv")

    def test_a_missing_query_directory_exits_non_zero(self, tmp_path):
        code = main(["--database", str(GENOMICS_DB), "--query-dir", str(tmp_path / "nope")])
        assert code == 1

    def test_a_directory_with_no_queries_exits_non_zero(self, tmp_path):
        code = main(["--database", str(GENOMICS_DB), "--query-dir", str(tmp_path)])
        assert code == 1

    def test_the_packet_database_is_not_modified_by_a_run(self, tmp_path):
        """data/genomics.duckdb is covered by MANIFEST.sha256."""
        import hashlib

        def digest() -> str:
            return hashlib.sha256(GENOMICS_DB.read_bytes()).hexdigest()

        before = digest()
        main([
            "--database", str(GENOMICS_DB),
            "--query-dir", str(QUERY_DIR),
            "--output-dir", str(tmp_path),
        ])
        assert digest() == before


class TestQ1CurrentResults:
    def test_one_row_per_model_and_compound(self, connection):
        rows = result_of(connection, "q1.sql")
        keys = [(r["model_id"], r["compound"]) for r in rows]
        assert len(keys) == len(set(keys))

    def test_source_duplicates_are_collapsed(self, connection):
        """736 source rows across three releases reduce to one per pair."""
        rows = result_of(connection, "q1.sql")
        source = connection.execute("SELECT count(*) FROM drug_response").fetchone()[0]
        assert len(rows) < source

    def test_model_ids_are_canonicalised(self, connection):
        """org-cr-304 in the source must come back as ORG-CR-304."""
        rows = result_of(connection, "q1.sql")
        assert all(r["model_id"] == r["model_id"].upper() for r in rows)
        assert any(r["model_id"] == "ORG-CR-304" for r in rows)

    def test_the_conflicting_duplicate_yields_exactly_one_row(self, connection):
        rows = [
            r for r in result_of(connection, "q1.sql")
            if r["model_id"] == "ORG-LU-665" and r["compound"] == "gemcitabine"
        ]
        assert len(rows) == 1

    def test_the_tie_break_is_deterministic(self, connection):
        """Running twice must give the same row for the conflicting duplicate."""
        first = result_of(connection, "q1.sql")
        second = result_of(connection, "q1.sql")
        assert first == second

    def test_the_latest_release_wins(self, connection):
        """A pair present in all three releases must return R2026.3."""
        rows = result_of(connection, "q1.sql")
        latest = connection.execute(
            "SELECT max(released_at) FROM drug_response"
        ).fetchone()[0]
        in_latest = {
            (r[0].upper(), r[1].lower())
            for r in connection.execute(
                "SELECT model_id, compound FROM drug_response WHERE released_at = ?",
                [latest],
            ).fetchall()
        }
        for row in rows:
            if (row["model_id"], row["compound"]) in in_latest:
                assert row["released_at"] == latest


class TestQ2TargetedTherapy:
    def test_all_three_kras_notations_are_found(self, connection):
        rows = result_of(connection, "q2.sql")
        notations = {r["kras_notation_as_recorded"] for r in rows}
        assert notations == {"G12C", "p.G12C", "p.Gly12Cys"}

    def test_eight_models_qualify(self, connection):
        assert len(result_of(connection, "q2.sql")) == 8

    def test_the_naive_match_would_have_found_only_two(self, connection):
        """Documents the size of the trap, and fails if the data changes."""
        naive = connection.execute(
            "SELECT count(*) FROM variants WHERE gene = 'KRAS' "
            "AND protein_change = 'G12C' AND vaf >= 0.10"
        ).fetchone()[0]
        assert naive == 2
        assert len(result_of(connection, "q2.sql")) > naive

    def test_the_naive_match_would_have_inverted_the_conclusion(self, connection):
        """The two bare-notation models are both non-responders.

        A naive query returns zero below-median models and would support the
        opposite scientific claim.
        """
        rows = result_of(connection, "q2.sql")
        bare = [r for r in rows if r["kras_notation_as_recorded"] == "G12C"]
        assert bare and all(
            r["sotorasib_vs_tissue"] == "at or above tissue median" for r in bare
        )
        below = [r for r in rows if r["sotorasib_vs_tissue"] == "below tissue median"]
        assert len(below) == 6

    def test_the_vaf_threshold_is_applied(self, connection):
        rows = result_of(connection, "q2.sql")
        assert all(r["vaf"] >= 0.10 for r in rows)

    def test_a_low_vaf_carrier_is_excluded(self, connection):
        """ORG-LU-211 carries p.G12C at VAF 0.061 and must not appear."""
        rows = result_of(connection, "q2.sql")
        assert "ORG-LU-211" not in {r["model_id"] for r in rows}

    def test_the_miscased_carrier_is_included(self, connection):
        """org-pa-553 appears only if the ID is normalised before joining."""
        rows = result_of(connection, "q2.sql")
        assert "ORG-PA-553" in {r["model_id"] for r in rows}

    def test_the_tissue_median_is_per_tissue(self, connection):
        rows = result_of(connection, "q2.sql")
        by_tissue = {r["tissue"]: r["median_tissue_auc"] for r in rows}
        assert len(set(by_tissue.values())) > 1, "medians must differ between tissues"


class TestQ3CompoundSummary:
    def test_every_compound_appears_once(self, connection):
        rows = result_of(connection, "q3.sql")
        compounds = [r["compound"] for r in rows]
        assert len(compounds) == len(set(compounds)) == 10

    def test_no_model_is_counted_twice(self, connection):
        """models_tested must never exceed the number of models in the registry."""
        rows = result_of(connection, "q3.sql")
        total_models = connection.execute("SELECT count(*) FROM models").fetchone()[0]
        assert all(r["models_tested"] <= total_models for r in rows)

    def test_censored_counts_do_not_exceed_tested_counts(self, connection):
        rows = result_of(connection, "q3.sql")
        assert all(r["models_censored_ic50"] <= r["models_tested"] for r in rows)

    def test_targeted_agents_are_censored_far_more_than_cytotoxics(self, connection):
        """Biological sanity: targeted drugs only work on matched models."""
        rows = {r["compound"]: r for r in result_of(connection, "q3.sql")}
        assert rows["gemcitabine"]["models_censored_ic50"] == 0
        assert rows["sotorasib"]["percent_censored"] > 50


class TestQ4DataQuality:
    def test_every_finding_names_a_severity_and_a_consequence(self, connection):
        rows = result_of(connection, "q4.sql")
        assert rows
        for row in rows:
            assert row["severity"] in {"high", "medium", "low"}
            assert row["consequence"]
            assert row["detail"]

    def test_the_kras_notation_problem_is_reported_as_high(self, connection):
        rows = result_of(connection, "q4.sql")
        match = next(r for r in rows if "notation" in r["issue"])
        assert match["severity"] == "high"

    @pytest.mark.parametrize(
        "needle",
        [
            "org-cr-304",       # mis-cased ID
            "org-pa-553",       # mis-cased ID
            "ORG-LU-999",       # orphan model
            "ORG-LU-876",       # conflicting copy_number
            "ORG-LU-665",       # conflicting AUC
            "1.12",             # AUC above 1
            "-0.5",             # negative IC50
            "1.3",              # VAF above 1
        ],
    )
    def test_each_known_problem_is_surfaced(self, connection, needle):
        rows = result_of(connection, "q4.sql")
        blob = " ".join(r["detail"] for r in rows)
        assert needle in blob, f"q4 does not report {needle}"

    def test_findings_are_ordered_by_severity(self, connection):
        rows = result_of(connection, "q4.sql")
        rank = {"high": 1, "medium": 2, "low": 3}
        severities = [rank[r["severity"]] for r in rows]
        assert severities == sorted(severities)
