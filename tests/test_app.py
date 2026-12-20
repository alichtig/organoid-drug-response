"""Tests for the app: validation rules, the manual-entry store, and the views.

The view tests use Streamlit's own headless harness, which executes the real
script and lets a test assert on what was rendered. They catch the class of
error that unit tests miss: a view that raises on a particular selection, or a
form that saves despite failing validation.
"""
from __future__ import annotations

import os
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from app.store import PlateRunEntry, Store
from app.validation import Severity, validate_exclusion, validate_plate_run

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_SCRIPT = str(REPO_ROOT / "app" / "main.py")

KNOWN_MODELS = {"ORG-LU-014", "ORG-LU-022", "ORG-CR-031", "ORG-OV-019"}
KNOWN_LAYOUTS = {"LAYOUT-A", "LAYOUT-B"}
EXISTING = {"MC384-10233", "MC384-10234"}
TODAY = date(2026, 11, 10)


def run(**overrides):
    kwargs = dict(
        plate_barcode="MC384-10240",
        model_id="ORG-LU-014",
        layout_id="A",
        seeded_date=date(2026, 11, 2),
        treated_date=date(2026, 11, 3),
        read_date=date(2026, 11, 6),
        operator="JK",
        notes="",
        known_models=KNOWN_MODELS,
        known_layouts=KNOWN_LAYOUTS,
        existing_barcodes=EXISTING,
        today=TODAY,
    )
    kwargs.update(overrides)
    return validate_plate_run(**kwargs)


class TestPlateRunValidation:
    def test_a_valid_run_passes(self):
        validated, problems = run()
        assert validated is not None
        assert not any(p.blocking for p in problems)
        assert validated.plate_barcode == "MC384-10240"

    def test_identifiers_are_canonicalised(self):
        validated, _ = run(plate_barcode="mc384 10240", model_id="org_lu_14", layout_id="layout a")
        assert validated is not None
        assert validated.plate_barcode == "MC384-10240"
        assert validated.model_id == "ORG-LU-014"
        assert validated.layout_id == "LAYOUT-A"

    def test_reformatting_is_surfaced_as_a_warning_not_hidden(self):
        _, problems = run(plate_barcode="mc384 10240")
        assert any(p.severity is Severity.WARNING and "Reformatted" in p.message for p in problems)

    def test_a_malformed_barcode_is_rejected(self):
        validated, problems = run(plate_barcode="PLATE-1")
        assert validated is None
        assert any(p.field == "plate_barcode" and p.blocking for p in problems)

    def test_a_duplicate_barcode_is_rejected(self):
        validated, problems = run(plate_barcode="MC384-10233")
        assert validated is None
        assert any("already registered" in p.message for p in problems)

    def test_an_unknown_model_is_rejected_with_a_suggestion(self):
        validated, problems = run(model_id="ORG-LU-015")
        assert validated is None
        message = next(p.message for p in problems if p.field == "model_id")
        assert "not in the model registry" in message
        assert "Did you mean" in message

    def test_an_unknown_tissue_code_is_rejected(self):
        validated, problems = run(model_id="ORG-ZZ-001")
        assert validated is None
        assert any(p.field == "model_id" and p.blocking for p in problems)

    def test_an_undefined_layout_is_rejected(self):
        validated, problems = run(layout_id="C")
        assert validated is None
        assert any("not defined in plate_layouts.xlsx" in p.message for p in problems)

    def test_a_missing_operator_is_rejected(self):
        validated, problems = run(operator="  ")
        assert validated is None
        assert any(p.field == "operator" for p in problems)

    def test_every_problem_is_reported_at_once(self):
        """A technician should not discover errors one submit at a time."""
        validated, problems = run(plate_barcode="nope", model_id="bad", layout_id="zzz")
        assert validated is None
        assert len({p.field for p in problems if p.blocking}) >= 3


class TestDateValidation:
    def test_a_missing_seeding_date_is_rejected(self):
        validated, problems = run(seeded_date=None)
        assert validated is None
        assert any(p.field == "seeded_date" for p in problems)

    def test_a_future_date_is_rejected(self):
        validated, problems = run(read_date=TODAY + timedelta(days=1))
        assert validated is None
        assert any("in the future" in p.message for p in problems)

    def test_treatment_before_seeding_is_rejected(self):
        validated, problems = run(
            seeded_date=date(2026, 11, 5), treated_date=date(2026, 11, 3)
        )
        assert validated is None
        assert any("before seeded" in p.message for p in problems)

    def test_reading_before_treatment_is_rejected(self):
        validated, problems = run(
            treated_date=date(2026, 11, 6), read_date=date(2026, 11, 4)
        )
        assert validated is None
        assert any("before treated" in p.message for p in problems)

    def test_blank_treatment_and_read_dates_are_allowed(self):
        """A plate is registered when seeded, before it is treated or read."""
        validated, problems = run(treated_date=None, read_date=None)
        assert validated is not None
        assert not any(p.blocking for p in problems)

    def test_an_implausible_gap_warns_but_does_not_block(self):
        validated, problems = run(
            seeded_date=date(2026, 8, 1), treated_date=date(2026, 11, 3)
        )
        assert validated is not None, "a long gap is unusual, not impossible"
        assert any(p.severity is Severity.WARNING and "unusually long" in p.message
                   for p in problems)


class TestExclusionValidation:
    def test_a_valid_exclusion_passes(self):
        assert validate_exclusion(
            well_id="F17", reason="Meniscus visible, signal unreliable",
            already_excluded=set(),
        ) == []

    @pytest.mark.parametrize("bad", ["Q1", "A25", "A0", "17F", ""])
    def test_a_malformed_well_is_rejected(self, bad):
        problems = validate_exclusion(
            well_id=bad, reason="a good enough reason", already_excluded=set()
        )
        assert any(p.field == "well_id" and p.blocking for p in problems)

    def test_an_empty_reason_is_rejected(self):
        problems = validate_exclusion(well_id="F17", reason="", already_excluded=set())
        assert any(p.field == "reason" and p.blocking for p in problems)

    def test_a_token_reason_is_rejected(self):
        """'x' is not a reason anyone can act on later."""
        problems = validate_exclusion(well_id="F17", reason="x", already_excluded=set())
        assert any(p.field == "reason" and p.blocking for p in problems)

    def test_an_already_excluded_well_warns(self):
        problems = validate_exclusion(
            well_id="F17", reason="a good enough reason", already_excluded={"F17"}
        )
        assert problems and all(not p.blocking for p in problems)

    def test_lowercase_wells_are_accepted(self):
        assert validate_exclusion(
            well_id="f17", reason="a good enough reason", already_excluded=set()
        ) == []


class TestStore:
    @pytest.fixture
    def store(self, tmp_path):
        with Store(tmp_path / "app_data.duckdb") as store:
            yield store

    def test_registering_a_run_writes_an_audit_row(self, store):
        store.register_plate_run(
            PlateRunEntry(
                plate_barcode="MC384-10240", model_id="ORG-LU-014", layout_id="LAYOUT-A",
                seeded_date=date(2026, 11, 2), treated_date=None, read_date=None,
                operator="JK", notes="first run",
            ),
            actor="AL",
        )
        trail = store.audit_trail()
        assert len(trail) == 1
        assert trail.iloc[0]["actor"] == "AL"
        assert trail.iloc[0]["action"] == "register_plate_run"
        assert trail.iloc[0]["target"] == "MC384-10240"

    def test_excluding_a_well_requires_a_reason(self, store):
        with pytest.raises(ValueError, match="reason is required"):
            store.exclude_well(
                plate_barcode="MC384-10233", well_id="F17", reason="   ", actor="AL"
            )

    def test_an_exclusion_is_queryable_and_audited(self, store):
        store.exclude_well(
            plate_barcode="MC384-10233", well_id="F17",
            reason="meniscus visible", actor="AL",
        )
        assert store.excluded_well_ids("MC384-10233") == {"F17"}
        assert store.exclusion_reasons("MC384-10233")["F17"] == "meniscus visible"
        assert store.audit_trail().iloc[0]["action"] == "exclude_well"

    def test_withdrawing_keeps_the_original_record(self, store):
        exclusion_id = store.exclude_well(
            plate_barcode="MC384-10233", well_id="F17", reason="mistake", actor="AL"
        )
        store.withdraw_exclusion(
            exclusion_id=exclusion_id, actor="AL", reason="excluded the wrong well"
        )
        assert store.excluded_well_ids("MC384-10233") == set()
        trail = store.audit_trail()
        assert {row["action"] for _, row in trail.iterrows()} == {
            "exclude_well", "withdraw_exclusion"
        }

    def test_withdrawing_requires_a_reason(self, store):
        exclusion_id = store.exclude_well(
            plate_barcode="MC384-10233", well_id="F17", reason="mistake", actor="AL"
        )
        with pytest.raises(ValueError, match="reason is required"):
            store.withdraw_exclusion(exclusion_id=exclusion_id, actor="AL", reason="")

    def test_exclusions_are_scoped_to_their_plate(self, store):
        store.exclude_well(
            plate_barcode="MC384-10233", well_id="F17", reason="a reason", actor="AL"
        )
        assert store.excluded_well_ids("MC384-10234") == set()

    def test_the_store_survives_being_reopened(self, tmp_path):
        """A pipeline re-run must not be able to destroy manual entries."""
        path = tmp_path / "app_data.duckdb"
        with Store(path) as store:
            store.exclude_well(
                plate_barcode="MC384-10233", well_id="F17", reason="a reason", actor="AL"
            )
        with Store(path) as reopened:
            assert reopened.excluded_well_ids("MC384-10233") == {"F17"}


# --------------------------------------------------------------------------
# View tests, via Streamlit's headless harness
# --------------------------------------------------------------------------

pytest.importorskip("streamlit.testing.v1")
from streamlit.testing.v1 import AppTest  # noqa: E402

DB = REPO_ROOT / "outputs" / "organoid.duckdb"
needs_database = pytest.mark.skipif(
    not DB.exists(), reason="run `python -m pipeline.run` first"
)


@needs_database
class TestViews:
    @pytest.fixture
    def app(self):
        at = AppTest.from_file(APP_SCRIPT, default_timeout=120)
        at.run()
        return at

    def test_the_app_starts_without_error(self, app):
        assert not app.exception
        assert app.title[0].value == "Drug-response overview"

    def test_all_six_views_are_offered(self, app):
        assert app.sidebar.radio[0].options == [
            "Overview", "Plate view", "Dose-response", "Results",
            "Data entry", "Audit trail",
        ]

    @pytest.mark.parametrize(
        "view", ["Plate view", "Dose-response", "Results", "Data entry", "Audit trail"]
    )
    def test_every_view_renders_without_raising(self, app, view):
        app.sidebar.radio[0].set_value(view).run()
        assert not app.exception, f"{view} raised: {app.exception}"

    def test_the_overview_counts_match_the_database(self, app):
        metrics = {m.label: m.value for m in app.metric}
        assert metrics["Plate reads"] == "7"
        assert metrics["Passed QC"] == "5 of 7"

    def test_failing_plates_are_surfaced_with_their_reasons(self, app):
        messages = " ".join(e.value for e in app.error)
        assert "MC384-10237" in messages
        assert "MC384-10236" in messages

    def test_the_results_view_offers_a_csv_download(self, app):
        app.sidebar.radio[0].set_value("Results").run()
        assert not app.exception
        assert app.get("download_button"), "the results table must be exportable"

    def test_the_dose_response_view_shows_its_summary_metrics(self, app):
        app.sidebar.radio[0].set_value("Dose-response").run()
        labels = {m.label for m in app.metric}
        assert {"IC50", "Emax", "AUC"} <= labels

    def test_a_censored_ic50_is_shown_as_a_bound_with_a_warning(self, app):
        app.sidebar.radio[0].set_value("Dose-response").run()
        app.selectbox[0].set_value("ORG-CR-031").run()
        app.selectbox[1].set_value("trametinib").run()
        ic50 = next(m.value for m in app.metric if m.label == "IC50")
        assert ic50.startswith(">"), "a censored IC50 must not look like a measurement"
        assert any("censored" in w.value for w in app.warning)

    def test_the_superseded_read_is_labelled_in_the_plate_view(self, app):
        app.sidebar.radio[0].set_value("Plate view").run()
        options = app.selectbox[0].options
        superseded = [o for o in options if "superseded" in o]
        assert superseded, "the duplicate read must be identifiable in the picker"
        app.selectbox[0].set_value(superseded[0]).run()
        assert any("superseded" in w.value.lower() for w in app.warning)

    def test_the_rotated_plate_is_labelled_in_the_plate_view(self, app):
        app.sidebar.radio[0].set_value("Plate view").run()
        rotated = [o for o in app.selectbox[0].options if "rotation corrected" in o]
        assert rotated
        app.selectbox[0].set_value(rotated[0]).run()
        assert any("rotated 180" in i.value for i in app.info)

    def test_data_entry_is_disabled_until_initials_are_given(self, app):
        app.sidebar.radio[0].set_value("Data entry").run()
        assert any("initials" in i.value for i in app.info)


class TestLaunchability:
    """Guards the way the app is actually started in the container.

    `streamlit run app/main.py` inserts the script's own directory onto
    sys.path, not the repository root. A test that imports the module normally
    cannot catch the resulting ImportError, because pytest has already put the
    repo root on the path -- so this test reproduces Streamlit's setup in a
    subprocess instead.
    """

    def test_the_app_imports_with_only_its_own_directory_on_the_path(self):
        import subprocess
        import sys as _sys

        script = (
            "import sys, os\n"
            f"sys.path.insert(0, {str(REPO_ROOT / 'app')!r})\n"
            f"os.chdir({str(REPO_ROOT)!r})\n"
            "import main\n"
            "print('OK')\n"
        )
        # -P (Python 3.11+) stops the interpreter prepending the current
        # directory to sys.path. Without it this test passes whether or not the
        # fix is present, because chdir'ing to the repo root would make `app`
        # importable from the cwd entry -- an entry `streamlit run` does not
        # have, which is exactly why the container failed and a naive test did
        # not. PYTHONPATH is cleared for the same reason.
        result = subprocess.run(
            [_sys.executable, "-P", "-c", script],
            capture_output=True,
            text=True,
            timeout=180,
            env={**os.environ, "PYTHONPATH": ""},
        )
        assert "ModuleNotFoundError" not in result.stderr, result.stderr[-800:]
        assert "OK" in result.stdout, result.stderr[-800:]
