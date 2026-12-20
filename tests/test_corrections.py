"""Tests for the correction audit trail."""
from __future__ import annotations

import pytest

from pipeline.corrections import Action, Confidence, CorrectionLog


@pytest.fixture
def log() -> CorrectionLog:
    return CorrectionLog()


def add(log: CorrectionLog, **overrides):
    defaults = dict(
        entity="run_sheet",
        record_id="MC384-10234",
        field="model_id",
        original_value="org_lu_22",
        corrected_value="ORG-LU-022",
        action=Action.CANONICALISED,
        reason="reformatted to the documented model ID pattern",
        evidence="docs/data_guide.md identifier table",
        confidence=Confidence.CERTAIN,
    )
    defaults.update(overrides)
    return log.record(**defaults)


class TestRecording:
    def test_a_correction_is_stored(self, log):
        add(log)
        assert len(log) == 1

    def test_fields_round_trip_to_a_database_row(self, log):
        correction = add(log)
        row = correction.as_row()
        assert row["original_value"] == "org_lu_22"
        assert row["corrected_value"] == "ORG-LU-022"
        assert row["action"] == "canonicalised"
        assert row["confidence"] == "certain"

    def test_enum_values_serialise_as_plain_strings(self, log):
        """DuckDB stores text, not Python enums."""
        row = add(log).as_row()
        assert isinstance(row["action"], str)
        assert isinstance(row["confidence"], str)

    def test_log_fields_name_the_evidence(self, log):
        fields = add(log).as_log_fields()
        assert fields["event"] == "correction"
        assert fields["evidence"] == "docs/data_guide.md identifier table"

    def test_dropped_record_has_no_corrected_value(self, log):
        correction = add(
            log,
            record_id="MC384-10239",
            field="*",
            corrected_value=None,
            action=Action.DROPPED,
            reason="plate dropped during transfer and discarded",
            evidence="data/raw/bench_notes.md, Wed 11/4 - RS",
            confidence=Confidence.CERTAIN,
        )
        assert correction.corrected_value is None
        assert correction.as_row()["corrected_value"] is None


class TestConfidenceSeparation:
    """Mechanical reformatting and evidence-based inference must stay distinct."""

    def test_needs_review_excludes_certain_corrections(self, log):
        add(log)  # certain: ORGPA007 -> ORG-PA-007
        assert log.needs_review() == []

    def test_needs_review_includes_inferred_corrections(self, log):
        add(log)
        add(
            log,
            record_id="MC384-10238",
            original_value="ORG-OV-091",
            corrected_value="ORG-OV-019",
            action=Action.INFERRED,
            reason="run sheet ID is not in the model registry; bench notes name OV-019",
            evidence="data/raw/bench_notes.md, 3 Nov - EH",
            confidence=Confidence.PROBABLE,
        )
        review = log.needs_review()
        assert len(review) == 1
        assert review[0].corrected_value == "ORG-OV-019"

    def test_filtering_by_action(self, log):
        add(log)
        add(log, action=Action.SUPERSEDED, record_id="MC384-10236")
        assert len(log.by_action(Action.SUPERSEDED)) == 1
        assert len(log.by_action(Action.CANONICALISED)) == 1

    def test_filtering_by_record(self, log):
        add(log)
        add(log, field="plate_barcode", original_value="mc384-10234")
        assert len(log.for_record("MC384-10234")) == 2
        assert log.for_record("MC384-99999") == []

    def test_summary_counts_by_action(self, log):
        add(log)
        add(log, field="plate_barcode")
        add(log, action=Action.EXCLUDED, record_id="MC384-10234:P1")
        assert log.summary() == {"canonicalised": 2, "excluded": 1}


class TestAppendOnly:
    def test_entries_returns_a_copy_so_callers_cannot_mutate_the_log(self, log):
        add(log)
        entries = log.entries
        entries.clear()
        assert len(log) == 1, "the log must not be emptied by a caller"

    def test_corrections_are_immutable(self, log):
        correction = add(log)
        with pytest.raises(Exception):
            correction.corrected_value = "something else"  # type: ignore[misc]
