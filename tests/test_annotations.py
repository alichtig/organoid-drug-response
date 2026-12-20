"""Tests for the bench-note annotation loader."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from pipeline.annotations import (
    AnnotationError,
    AnnotationKind,
    load_annotations,
    rotate_well_180,
    scope_to_wells,
)
from pipeline.corrections import Confidence

#: The real annotations file, so a typo in it fails the suite.
REAL_ANNOTATIONS = Path(__file__).resolve().parent.parent / "annotations" / "bench_notes.toml"

MINIMAL = """\
schema_version = 1
source_file = "data/raw/bench_notes.md"

[[annotation]]
id = "BN-001"
kind = "flag_plate"
plate = "MC384-10237"
scope = "plate"
reason = "test"
source_entry = "Sat 11/7 - RS"
source_quote = "the multichannel was sticking"
confidence = "certain"
"""


@pytest.fixture
def write_annotations(tmp_path: Path):
    def _write(content: str) -> Path:
        path = tmp_path / "bench_notes.toml"
        path.write_text(content, encoding="utf-8")
        return path

    return _write


class TestRotation:
    @pytest.mark.parametrize(
        "well,expected",
        [("A1", "P24"), ("P24", "A1"), ("A24", "P1"), ("P1", "A24"), ("H12", "I13")],
    )
    def test_corners_and_centre_map_correctly(self, well, expected):
        assert rotate_well_180(well) == expected

    def test_rotation_is_its_own_inverse(self):
        """Applying it twice must return every well to itself."""
        for row in "ABCDEFGHIJKLMNOP":
            for column in range(1, 25):
                well = f"{row}{column}"
                assert rotate_well_180(rotate_well_180(well)) == well

    def test_rotation_is_a_bijection_over_all_384_wells(self):
        wells = [f"{r}{c}" for r in "ABCDEFGHIJKLMNOP" for c in range(1, 25)]
        assert len({rotate_well_180(w) for w in wells}) == 384

    @pytest.mark.parametrize("bad", ["Q1", "A25", "A0", "", "1A"])
    def test_invalid_wells_raise(self, bad):
        with pytest.raises(AnnotationError):
            rotate_well_180(bad)


class TestScopes:
    def test_plate_scope_covers_384_wells(self):
        assert len(scope_to_wells("plate")) == 384

    def test_row_scope_covers_24_wells(self):
        wells = scope_to_wells("row:P")
        assert len(wells) == 24
        assert "P1" in wells and "P24" in wells and "O1" not in wells

    def test_column_scope_covers_16_wells(self):
        wells = scope_to_wells("column:3")
        assert len(wells) == 16
        assert wells[0] == "A3" and wells[-1] == "P3"

    def test_single_well_scope(self):
        assert scope_to_wells("well:F17") == ["F17"]

    @pytest.mark.parametrize("bad", ["row:Q", "column:25", "well:F25", "rows P", "P"])
    def test_malformed_scopes_raise(self, bad):
        with pytest.raises(AnnotationError):
            scope_to_wells(bad)


class TestValidation:
    """A typo in the annotations file must fail at load, not mid-run."""

    def test_minimal_file_loads(self, write_annotations):
        annotations = load_annotations(write_annotations(MINIMAL))
        assert len(annotations) == 1

    def test_unknown_kind_raises_and_lists_valid_kinds(self, write_annotations):
        path = write_annotations(MINIMAL.replace('kind = "flag_plate"', 'kind = "frobnicate"'))
        with pytest.raises(AnnotationError, match="unknown kind"):
            load_annotations(path)

    def test_unknown_confidence_raises(self, write_annotations):
        path = write_annotations(MINIMAL.replace('confidence = "certain"', 'confidence = "maybe"'))
        with pytest.raises(AnnotationError, match="unknown confidence"):
            load_annotations(path)

    def test_missing_common_field_raises(self, write_annotations):
        path = write_annotations(MINIMAL.replace('source_quote = "the multichannel was sticking"\n', ""))
        with pytest.raises(AnnotationError, match="source_quote"):
            load_annotations(path)

    def test_kind_specific_required_field_is_enforced(self, write_annotations):
        """correct_field without a target field would silently do nothing."""
        content = MINIMAL.replace('kind = "flag_plate"', 'kind = "correct_field"')
        with pytest.raises(AnnotationError, match="requires field"):
            load_annotations(write_annotations(content))

    def test_duplicate_id_raises(self, write_annotations):
        duplicated = MINIMAL + MINIMAL.split("\n\n", 1)[1]
        with pytest.raises(AnnotationError, match="duplicate annotation id"):
            load_annotations(write_annotations(duplicated))

    def test_bad_scope_fails_at_load_time(self, write_annotations):
        path = write_annotations(MINIMAL.replace('scope = "plate"', 'scope = "row:Q"'))
        with pytest.raises(AnnotationError, match="cannot parse scope"):
            load_annotations(path)

    def test_unsupported_schema_version_raises(self, write_annotations):
        path = write_annotations(MINIMAL.replace("schema_version = 1", "schema_version = 99"))
        with pytest.raises(AnnotationError, match="schema_version"):
            load_annotations(path)

    def test_empty_file_raises(self, write_annotations):
        with pytest.raises(AnnotationError, match="no annotations"):
            load_annotations(write_annotations("schema_version = 1\n"))

    def test_missing_file_raises(self, tmp_path):
        with pytest.raises(AnnotationError, match="not found"):
            load_annotations(tmp_path / "nope.toml")

    def test_plate_barcode_is_canonicalised_on_load(self, write_annotations):
        path = write_annotations(MINIMAL.replace('plate = "MC384-10237"', 'plate = "mc384 10237"'))
        assert load_annotations(path).annotations[0].plate == "MC384-10237"


@pytest.fixture(scope="module")
def annotations():
    """The real transcription, loaded once for the whole module."""
    return load_annotations(REAL_ANNOTATIONS)


class TestRealAnnotationsFile:
    """Guards the hand-maintained transcription of bench_notes.md."""

    def test_it_loads(self, annotations):
        assert len(annotations) >= 8

    def test_every_annotation_cites_a_quote_and_an_entry(self, annotations):
        for annotation in annotations:
            assert annotation.source_quote, f"{annotation.id} has no source quote"
            assert annotation.source_entry, f"{annotation.id} has no source entry"
            assert annotation.reason, f"{annotation.id} has no reason"

    def test_evidence_citation_names_the_file_and_the_id(self, annotations):
        evidence = annotations.by_id("BN-003").evidence
        assert "bench_notes.md" in evidence
        assert "BN-003" in evidence

    def test_the_rotated_plate_is_10235(self, annotations):
        rotated = annotations.of_kind(AnnotationKind.ROTATE_180)
        assert [a.plate for a in rotated] == ["MC384-10235"]
        assert annotations.is_rotated("MC384-10235")
        assert not annotations.is_rotated("MC384-10233")

    def test_row_p_of_10234_is_excluded(self, annotations):
        excluded = annotations.excluded_wells("MC384-10234")
        assert len(excluded) == 24
        assert set(excluded) == {f"P{c}" for c in range(1, 25)}
        assert excluded["P1"].id == "BN-004"

    def test_no_wells_are_excluded_on_the_other_plates(self, annotations):
        for barcode in ("MC384-10233", "MC384-10235", "MC384-10236", "MC384-10237"):
            assert annotations.excluded_wells(barcode) == {}

    def test_10236_has_a_superseded_read_with_both_timestamps(self, annotations):
        (supersede,) = annotations.superseded_reads("MC384-10236")
        assert supersede.superseded_read_time == datetime(2026, 11, 7, 10, 17, 5)
        assert supersede.preferred_read_time == datetime(2026, 11, 7, 10, 50, 14)

    def test_10239_is_recorded_as_having_no_data(self, annotations):
        assert annotations.plates_with_no_data() == {"MC384-10239"}

    def test_the_model_id_correction_targets_the_registry_entry(self, annotations):
        correction = annotations.by_id("BN-001")
        assert correction.kind is AnnotationKind.CORRECT_FIELD
        assert correction.field_name == "model_id"
        assert correction.from_value == "ORG-OV-091"
        assert correction.to_value == "ORG-OV-019"
        assert correction.confidence is Confidence.PROBABLE

    def test_judgement_calls_are_not_marked_certain(self, annotations):
        """The inferred ID and the unresolved conflicts must invite review."""
        for annotation_id in ("BN-001", "BN-002", "BN-008"):
            assert annotations.by_id(annotation_id).confidence is not Confidence.CERTAIN

    def test_notes_without_consequence_are_recorded_as_no_action(self, annotations):
        """Documents that every note was read, including the inert ones."""
        assert len(annotations.of_kind(AnnotationKind.NO_ACTION)) >= 2

    def test_actionable_excludes_the_no_action_records(self, annotations):
        assert len(annotations.actionable()) < len(annotations)
