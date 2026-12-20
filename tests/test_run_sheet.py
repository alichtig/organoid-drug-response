"""Tests for the run sheet and model registry loader."""
from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from pipeline.annotations import AnnotationSet, load_annotations
from pipeline.corrections import Action, Confidence, CorrectionLog
from pipeline.run_sheet import (
    RunSheetError,
    load_model_registry,
    load_run_sheet,
)

REGISTRY = """\
Model ID,Tissue,Diagnosis,Date Established,Status
ORG-LU-014,Lung,Lung adenocarcinoma (KRAS G12C),2024-05-14,Active
ORG-LU-022,Lung,Lung adenocarcinoma (EGFR L858R),2024-09-03,Active
ORG-CR-031,Colorectal,Colorectal adenocarcinoma (KRAS G12D),2025-01-28,Active
ORG-OV-019,Ovary,High-grade serous carcinoma (BRCA1),2024-02-26,Active
"""

RUN_SHEET = """\
Plate Barcode,Model,Layout,Seeded,Treated,Read,Operator,Comments
MC384-10233,ORG-LU-014,LAYOUT-A,2026-11-02,2026-11-03,2026-11-06,JK,
mc384-10234,org_lu_22,A,11/2/2026,11/3/2026,11/6/2026,JK,
MC384 10235,ORG-CR-31,Layout A,02/11/2026,03/11/2026,06/11/2026,EH,
"""

READER_DATES = {
    "MC384-10233": date(2026, 11, 6),
    "MC384-10234": date(2026, 11, 6),
    "MC384-10235": date(2026, 11, 6),
}

NO_ANNOTATIONS = AnnotationSet(annotations=[], source_file="test")


@pytest.fixture
def log() -> CorrectionLog:
    return CorrectionLog()


@pytest.fixture
def write_csv(tmp_path: Path):
    def _write(content: str, name: str) -> Path:
        path = tmp_path / name
        path.write_text(content, encoding="utf-8")
        return path

    return _write


@pytest.fixture
def models(write_csv, log):
    return load_model_registry(write_csv(REGISTRY, "model_registry.csv"), log)


def load(write_csv, models, log, *, content=RUN_SHEET, annotations=NO_ANNOTATIONS,
         reader_dates=None):
    return load_run_sheet(
        write_csv(content, "run_sheet.csv"),
        models=models,
        annotations=annotations,
        reader_read_dates=READER_DATES if reader_dates is None else reader_dates,
        log=log,
    )


class TestRegistry:
    def test_registry_loads(self, models):
        assert len(models) == 4
        assert models["ORG-LU-014"].tissue == "Lung"

    def test_established_date_is_parsed(self, models):
        assert models["ORG-LU-014"].established_date == date(2024, 5, 14)

    def test_active_status(self, models):
        assert models["ORG-LU-014"].is_active

    def test_duplicate_model_raises(self, write_csv, log):
        content = REGISTRY + "ORG-LU-014,Lung,Duplicate,2024-05-14,Active\n"
        with pytest.raises(RunSheetError, match="duplicate model"):
            load_model_registry(write_csv(content, "r.csv"), log)

    def test_empty_registry_raises(self, write_csv, log):
        header = REGISTRY.splitlines()[0] + "\n"
        with pytest.raises(RunSheetError, match="empty"):
            load_model_registry(write_csv(header, "r.csv"), log)

    def test_unparseable_model_id_raises(self, write_csv, log):
        content = REGISTRY + "NOT-A-MODEL,Lung,x,2024-01-01,Active\n"
        with pytest.raises(RunSheetError, match="model ID"):
            load_model_registry(write_csv(content, "r.csv"), log)


class TestCanonicalisation:
    def test_all_identifier_spellings_are_normalised(self, write_csv, models, log):
        sheet = load(write_csv, models, log)
        assert [r.plate_barcode for r in sheet] == [
            "MC384-10233",
            "MC384-10234",
            "MC384-10235",
        ]
        assert [r.model_id for r in sheet] == ["ORG-LU-014", "ORG-LU-022", "ORG-CR-031"]
        assert [r.layout_id for r in sheet] == ["LAYOUT-A", "LAYOUT-A", "LAYOUT-A"]

    def test_each_reformat_emits_a_certain_correction(self, write_csv, models, log):
        load(write_csv, models, log)
        canonicalised = log.by_action(Action.CANONICALISED)
        assert canonicalised, "reformatting must not be silent"
        assert all(c.confidence is Confidence.CERTAIN for c in canonicalised)

    def test_the_already_canonical_row_needs_no_identifier_correction(
        self, write_csv, models, log
    ):
        load(write_csv, models, log)
        fields = {c.field for c in log.for_record("MC384-10233")}
        assert "plate_barcode" not in fields
        assert "model_id" not in fields

    def test_duplicate_barcode_raises(self, write_csv, models, log):
        content = RUN_SHEET + "MC384-10233,ORG-LU-014,A,2026-11-02,2026-11-03,2026-11-06,JK,\n"
        with pytest.raises(RunSheetError, match="duplicate plate barcode"):
            load(write_csv, models, log, content=content)


class TestDateResolution:
    def test_opposite_conventions_in_one_file_both_resolve(self, write_csv, models, log):
        """10234 is month-first and 10235 day-first; both read 6 November."""
        sheet = load(write_csv, models, log)
        assert sheet.by_barcode("MC384-10234").read_date == date(2026, 11, 6)
        assert sheet.by_barcode("MC384-10235").read_date == date(2026, 11, 6)

    def test_the_convention_carries_to_the_other_dates_in_the_row(
        self, write_csv, models, log
    ):
        sheet = load(write_csv, models, log)
        run = sheet.by_barcode("MC384-10235")
        assert (run.seeded_date, run.treated_date) == (date(2026, 11, 2), date(2026, 11, 3))

    def test_the_correction_names_the_instrument_as_evidence(self, write_csv, models, log):
        load(write_csv, models, log)
        date_fixes = [c for c in log.for_record("MC384-10235") if c.field == "read_date"]
        assert date_fixes
        assert "reader read date" in date_fixes[0].evidence

    def test_without_reader_dates_ambiguous_rows_are_flagged_not_guessed(
        self, write_csv, models, log
    ):
        sheet = load(write_csv, models, log, reader_dates={})
        run = sheet.by_barcode("MC384-10235")
        assert run.read_date is None
        assert any("unresolved" in issue for issue in run.issues)

    def test_out_of_order_dates_are_reported(self, write_csv, models, log):
        content = (
            RUN_SHEET
            + "MC384-10240,ORG-LU-014,A,2026-11-09,2026-11-03,2026-11-06,JK,\n"
        )
        sheet = load(write_csv, models, log, content=content)
        assert any("out of order" in i for i in sheet.by_barcode("MC384-10240").issues)

    def test_blank_dates_are_allowed(self, write_csv, models, log):
        content = RUN_SHEET + "MC384-10239,ORG-LU-014,A,2026-11-03,,,RS,discarded\n"
        sheet = load(write_csv, models, log, content=content)
        run = sheet.by_barcode("MC384-10239")
        assert run.seeded_date == date(2026, 11, 3)
        assert run.treated_date is None and run.read_date is None
        assert not run.is_complete


class TestRegistryReconciliation:
    def test_model_absent_from_the_registry_is_flagged(self, write_csv, models, log):
        content = RUN_SHEET + "MC384-10238,ORG-OV-091,B,2026-11-03,2026-11-04,2026-11-07,EH,\n"
        sheet = load(write_csv, models, log, content=content)
        run = sheet.by_barcode("MC384-10238")
        assert any("not in the model registry" in i for i in run.issues)
        assert any(
            c.field == "model_id" and c.action is Action.FLAGGED
            for c in log.for_record("MC384-10238")
        )

    def test_unscreened_registry_models_are_reported(self, write_csv, models, log):
        sheet = load(write_csv, models, log)
        assert "ORG-OV-019" in sheet.unscreened_models()

    def test_model_lookup_from_a_plate(self, write_csv, models, log):
        sheet = load(write_csv, models, log)
        model = sheet.model_for("MC384-10234")
        assert model is not None and "EGFR L858R" in model.diagnosis


class TestAnnotationDrivenCorrections:
    @pytest.fixture
    def real_annotations(self):
        path = Path(__file__).resolve().parent.parent / "annotations" / "bench_notes.toml"
        return load_annotations(path)

    def test_the_wrong_model_id_is_corrected_with_its_evidence(
        self, write_csv, models, log, real_annotations
    ):
        content = RUN_SHEET + "MC384-10238,ORG-OV-091,layout b,2026-11-03,2026-11-04,2026-11-07,EH,myco pending\n"
        sheet = load(
            write_csv, models, log, content=content, annotations=real_annotations,
            reader_dates={**READER_DATES, "MC384-10238": date(2026, 11, 7)},
        )
        assert sheet.by_barcode("MC384-10238").model_id == "ORG-OV-019"
        inferred = log.by_action(Action.INFERRED)
        assert len(inferred) == 1
        assert inferred[0].confidence is Confidence.PROBABLE
        assert "bench_notes.md" in inferred[0].evidence
        assert "BN-001" in inferred[0].evidence

    def test_the_corrected_model_is_no_longer_flagged_as_missing(
        self, write_csv, models, log, real_annotations
    ):
        """Order matters: the annotation must be applied before the registry check."""
        content = RUN_SHEET + "MC384-10238,ORG-OV-091,layout b,2026-11-03,2026-11-04,2026-11-07,EH,\n"
        sheet = load(
            write_csv, models, log, content=content, annotations=real_annotations,
            reader_dates={**READER_DATES, "MC384-10238": date(2026, 11, 7)},
        )
        assert not any(
            "not in the model registry" in i
            for i in sheet.by_barcode("MC384-10238").issues
        )

    def test_a_stale_annotation_raises_rather_than_misapplying(
        self, write_csv, models, log, real_annotations
    ):
        """If someone fixes the run sheet, BN-001 no longer matches and must not
        be applied blindly to whatever is there now."""
        content = RUN_SHEET + "MC384-10238,ORG-OV-019,layout b,2026-11-03,2026-11-04,2026-11-07,EH,\n"
        with pytest.raises(RunSheetError, match="stale"):
            load(
                write_csv, models, log, content=content, annotations=real_annotations,
                reader_dates={**READER_DATES, "MC384-10238": date(2026, 11, 7)},
            )

    def test_the_operator_conflict_is_flagged_but_the_value_is_unchanged(
        self, write_csv, models, log, real_annotations
    ):
        content = RUN_SHEET + "MC384-10238,ORG-OV-091,layout b,2026-11-03,2026-11-04,2026-11-07,EH,\n"
        sheet = load(
            write_csv, models, log, content=content, annotations=real_annotations,
            reader_dates={**READER_DATES, "MC384-10238": date(2026, 11, 7)},
        )
        run = sheet.by_barcode("MC384-10238")
        assert run.operator == "EH", "a flagged conflict must not overwrite the record"
        assert any("BN-002" in i for i in run.issues)

    def test_a_discarded_plate_is_marked_as_expecting_no_data(
        self, write_csv, models, log, real_annotations
    ):
        content = RUN_SHEET + "MC384-10239,ORG-LU-014,LAYOUT-A,2026-11-03,,,RS,dropped plate\n"
        sheet = load(
            write_csv, models, log, content=content, annotations=real_annotations
        )
        assert sheet.by_barcode("MC384-10239").expects_data is False
        assert len(sheet.expecting_data()) == len(sheet) - 1
