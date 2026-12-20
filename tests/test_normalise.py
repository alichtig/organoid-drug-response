"""Tests for plate assembly and normalisation.

These are integration tests: they build a synthetic reader export and a
synthetic layout, apply real annotations, and check that corrections reach the
well records. Expected normalised values are computed by hand in the test body.
"""
from __future__ import annotations

import statistics as stats
from pathlib import Path

import pytest
from openpyxl import Workbook

from pipeline.annotations import AnnotationSet, load_annotations
from pipeline.corrections import Action, CorrectionLog
from pipeline.layouts import build_layout
from pipeline.normalise import assemble_plate
from pipeline.qc import QCStatus
from pipeline.reader_export import parse_reader_export
from tests.conftest import CONTROLS_A, FULL_TREATMENTS_A, build_export, build_grid, build_layout_sheet

HIGHEST_FIRST = (
    "Highest concentration in the FIRST column of each block (col 3 and col 13), "
    "then stepping down."
)
REAL_ANNOTATIONS = Path(__file__).resolve().parent.parent / "annotations" / "bench_notes.toml"

NO_ANNOTATIONS = AnnotationSet(annotations=[], source_file="test")


@pytest.fixture
def layout_a():
    workbook = Workbook()
    workbook.remove(workbook.active)
    ws = build_layout_sheet(
        workbook,
        "LAYOUT-A",
        direction_note=HIGHEST_FIRST,
        treatments=FULL_TREATMENTS_A,
        controls=CONTROLS_A,
    )
    return build_layout(ws, "LAYOUT-A")


@pytest.fixture
def real_annotations():
    return load_annotations(REAL_ANNOTATIONS)


@pytest.fixture
def log():
    return CorrectionLog()


def synthetic_grid(*, vehicle: int, positive: int, treatment: int, overrides=None):
    """A Layout A style grid: columns 1-2 vehicle, 23-24 positive, rest treated."""
    overrides = dict(overrides or {})
    for row in "ABCDEFGHIJKLMNOP":
        for column in range(1, 25):
            if column in (1, 2):
                value = vehicle
            elif column in (23, 24):
                value = positive
            else:
                value = treatment
            overrides.setdefault(f"{row}{column}", str(value))
    return build_grid(treatment, overrides=overrides)


def assemble(barcode, grid, layout, annotations, log, write_export, read_index=0):
    path = write_export(build_export([(barcode, grid)]), name=f"LS9_{barcode}.txt")
    read = parse_reader_export(path)[read_index]
    return assemble_plate(
        read, layout=layout, model_id="ORG-LU-014", annotations=annotations, log=log
    )


class TestNormalisation:
    def test_every_well_is_present_after_assembly(self, layout_a, log, write_export):
        grid = synthetic_grid(vehicle=200_000, positive=5_000, treatment=100_000)
        result = assemble("MC384-10233", grid, layout_a, NO_ANNOTATIONS, log, write_export)
        assert len(result.wells) == 384

    def test_hand_computed_percent_viability(self, layout_a, log, write_export):
        """vehicle 200,000 and positive 5,000 give a window of 195,000.
        A treatment well at 100,000 is 100 * 95,000/195,000 = 48.7179%."""
        grid = synthetic_grid(vehicle=200_000, positive=5_000, treatment=100_000)
        result = assemble("MC384-10233", grid, layout_a, NO_ANNOTATIONS, log, write_export)
        treated = next(w for w in result.wells if w.content_kind == "treatment")
        assert treated.percent_viability == pytest.approx(100 * 95_000 / 195_000)

    def test_control_wells_anchor_at_one_hundred_and_zero(self, layout_a, log, write_export):
        grid = synthetic_grid(vehicle=200_000, positive=5_000, treatment=100_000)
        result = assemble("MC384-10233", grid, layout_a, NO_ANNOTATIONS, log, write_export)
        vehicle = next(w for w in result.wells if w.content_kind == "vehicle")
        positive = next(w for w in result.wells if w.content_kind == "positive")
        assert vehicle.percent_viability == pytest.approx(100.0)
        assert positive.percent_viability == pytest.approx(0.0)

    def test_layout_metadata_reaches_the_well(self, layout_a, log, write_export):
        grid = synthetic_grid(vehicle=200_000, positive=5_000, treatment=100_000)
        result = assemble("MC384-10233", grid, layout_a, NO_ANNOTATIONS, log, write_export)
        well = next(w for w in result.wells if w.well_id == "A3")
        assert well.compound == "trametinib"
        assert well.concentration_um == pytest.approx(1.0)
        assert well.dose_index == 10
        assert well.replicate_block == 1


class TestReaderFlags:
    def test_a_flagged_well_is_excluded_and_unnormalised(self, layout_a, log, write_export):
        grid = synthetic_grid(
            vehicle=200_000, positive=5_000, treatment=100_000, overrides={"F17": "OVRFLW"}
        )
        result = assemble("MC384-10233", grid, layout_a, NO_ANNOTATIONS, log, write_export)
        well = next(w for w in result.wells if w.well_id == "F17")
        assert well.raw_value is None
        assert well.excluded
        assert well.percent_viability is None
        assert "overflow" in well.exclusion_reason

    def test_the_exclusion_is_recorded_as_a_correction(self, layout_a, log, write_export):
        grid = synthetic_grid(
            vehicle=200_000, positive=5_000, treatment=100_000, overrides={"F17": "OVRFLW"}
        )
        assemble("MC384-10233", grid, layout_a, NO_ANNOTATIONS, log, write_export)
        excluded = log.by_action(Action.EXCLUDED)
        assert len(excluded) == 1
        assert "F17" in excluded[0].record_id

    def test_a_flagged_well_does_not_distort_the_controls(self, layout_a, log, write_export):
        """An OVRFLW vehicle well must not be counted as a control value."""
        grid = synthetic_grid(
            vehicle=200_000, positive=5_000, treatment=100_000, overrides={"A1": "OVRFLW"}
        )
        result = assemble("MC384-10233", grid, layout_a, NO_ANNOTATIONS, log, write_export)
        assert result.qc.vehicle_n == 31
        assert result.qc.vehicle_mean == pytest.approx(200_000)


class TestRotation:
    def test_an_inverted_plate_fails_qc_without_the_annotation(
        self, layout_a, log, write_export
    ):
        """Grid written as if loaded rotated: controls land in the wrong columns."""
        grid = synthetic_grid(vehicle=5_000, positive=200_000, treatment=100_000)
        result = assemble("MC384-10233", grid, layout_a, NO_ANNOTATIONS, log, write_export)
        assert result.qc.status is QCStatus.FAIL
        assert any("polarity" in f for f in result.qc.failures)

    def test_the_rotation_annotation_repairs_it(
        self, layout_a, log, write_export, real_annotations
    ):
        """MC384-10235 carries BN-003, so the same grid now passes."""
        grid = synthetic_grid(vehicle=5_000, positive=200_000, treatment=100_000)
        result = assemble("MC384-10235", grid, layout_a, real_annotations, log, write_export)
        assert result.rotated
        assert result.qc.status is QCStatus.PASS
        assert result.qc.vehicle_mean == pytest.approx(200_000)

    def test_the_source_position_is_retained_for_audit(
        self, layout_a, log, write_export, real_annotations
    ):
        grid = synthetic_grid(vehicle=5_000, positive=200_000, treatment=100_000)
        result = assemble("MC384-10235", grid, layout_a, real_annotations, log, write_export)
        well = next(w for w in result.wells if w.well_id == "P24")
        assert well.source_well_id == "A1"

    def test_the_rotation_is_recorded_as_a_correction(
        self, layout_a, log, write_export, real_annotations
    ):
        grid = synthetic_grid(vehicle=5_000, positive=200_000, treatment=100_000)
        assemble("MC384-10235", grid, layout_a, real_annotations, log, write_export)
        rotations = [c for c in log if c.field == "well_mapping"]
        assert len(rotations) == 1
        assert "BN-003" in rotations[0].evidence


class TestAnnotatedExclusions:
    def test_row_p_of_10234_is_excluded(self, layout_a, log, write_export, real_annotations):
        grid = synthetic_grid(vehicle=200_000, positive=5_000, treatment=100_000)
        result = assemble("MC384-10234", grid, layout_a, real_annotations, log, write_export)
        excluded = [w for w in result.wells if w.excluded]
        assert len(excluded) == 24
        assert {w.row for w in excluded} == {"P"}
        assert all("BN-004" in w.exclusion_reason for w in excluded)

    def test_excluded_control_wells_leave_the_control_count(
        self, layout_a, log, write_export, real_annotations
    ):
        """Row P holds two vehicle wells (P1, P2) and two positive (P23, P24)."""
        grid = synthetic_grid(vehicle=200_000, positive=5_000, treatment=100_000)
        result = assemble("MC384-10234", grid, layout_a, real_annotations, log, write_export)
        assert result.qc.vehicle_n == 30
        assert result.qc.positive_n == 30

    def test_other_plates_are_untouched(self, layout_a, log, write_export, real_annotations):
        grid = synthetic_grid(vehicle=200_000, positive=5_000, treatment=100_000)
        result = assemble("MC384-10233", grid, layout_a, real_annotations, log, write_export)
        assert [w for w in result.wells if w.excluded] == []


class TestSupersededReads:
    def test_a_passing_read_contributes_to_results(
        self, layout_a, log, write_export, real_annotations
    ):
        grid = synthetic_grid(vehicle=200_000, positive=5_000, treatment=100_000)
        result = assemble("MC384-10233", grid, layout_a, real_annotations, log, write_export)
        assert result.contributes_to_results

    def test_a_failing_read_does_not_contribute(self, layout_a, log, write_export):
        grid = synthetic_grid(vehicle=10_000, positive=8_000, treatment=9_000)
        result = assemble("MC384-10233", grid, layout_a, NO_ANNOTATIONS, log, write_export)
        assert not result.qc.passed
        assert not result.contributes_to_results

    def test_plate_level_bench_note_failure_is_applied(
        self, layout_a, log, write_export, real_annotations
    ):
        """MC384-10237 carries BN-006 and must fail even on clean controls."""
        grid = synthetic_grid(vehicle=200_000, positive=5_000, treatment=100_000)
        result = assemble("MC384-10237", grid, layout_a, real_annotations, log, write_export)
        assert result.qc.status is QCStatus.FAIL
        assert any("BN-006" in f for f in result.qc.failures)
        assert not result.contributes_to_results
