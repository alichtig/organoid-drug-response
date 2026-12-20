"""Tests for identifier canonicalisation and date resolution."""
from __future__ import annotations

from datetime import date

import pytest

from pipeline.identifiers import (
    DateError,
    IdentifierError,
    canonical_model_id,
    canonical_operator,
    canonical_plate_barcode,
    date_candidates,
    infer_day_first,
    operator_from_login,
    resolve_date,
)


class TestPlateBarcode:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("MC384-10233", "MC384-10233"),   # canonical already
            ("mc384-10234", "MC384-10234"),   # lowercase
            ("MC384 10235", "MC384-10235"),   # space instead of hyphen
            ("MC38410236", "MC384-10236"),    # no separator
            ("MC384-10237 ", "MC384-10237"),  # trailing space
            ("MC384_10238", "MC384-10238"),   # underscore
            ("MC384\u201310239", "MC384-10239"),  # en dash
        ],
    )
    def test_every_run_sheet_spelling(self, raw, expected):
        assert canonical_plate_barcode(raw) == expected

    @pytest.mark.parametrize("raw", ["MC384-1023", "MC384-102333", "PLATE-10233", "10233", ""])
    def test_malformed_barcodes_raise(self, raw):
        with pytest.raises(IdentifierError, match="plate barcode"):
            canonical_plate_barcode(raw)


class TestModelId:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("ORG-LU-014", "ORG-LU-014"),
            ("org_lu_22", "ORG-LU-022"),    # underscores and unpadded
            ("ORG-CR-31", "ORG-CR-031"),    # unpadded
            ("ORGPA007", "ORG-PA-007"),     # no separators
            ("  org-br-045  ", "ORG-BR-045"),
        ],
    )
    def test_every_run_sheet_spelling(self, raw, expected):
        assert canonical_model_id(raw) == expected

    def test_zero_padding_unifies_the_same_model(self):
        """ORG-LU-22 and ORG-LU-022 must not become two different models."""
        assert canonical_model_id("ORG-LU-22") == canonical_model_id("ORG-LU-022")

    def test_unknown_tissue_code_raises_with_the_valid_set(self):
        with pytest.raises(IdentifierError, match="unknown tissue code"):
            canonical_model_id("ORG-ZZ-001")

    def test_well_formed_but_nonexistent_id_still_canonicalises(self):
        """ORG-OV-091 is correctly formatted; that it does not exist in the
        registry is a referential problem, not a formatting one, and is caught
        at the registry cross-check rather than here."""
        assert canonical_model_id("ORG-OV-091") == "ORG-OV-091"


class TestOperator:
    def test_initials_are_uppercased(self):
        assert canonical_operator(" jk ") == "JK"

    @pytest.mark.parametrize(
        "login,initials", [("jkim", "JK"), ("rsingh", "RS"), ("JKIM", "JK")]
    )
    def test_instrument_logins_map_to_bench_initials(self, login, initials):
        assert operator_from_login(login) == initials

    def test_unknown_login_returns_none(self):
        assert operator_from_login("unknown") is None


class TestDateCandidates:
    def test_iso_is_unambiguous(self):
        candidates = date_candidates("2026-11-02")
        assert candidates.iso == date(2026, 11, 2)
        assert not candidates.is_ambiguous
        assert candidates.unambiguous == date(2026, 11, 2)

    def test_both_components_under_thirteen_is_ambiguous(self):
        candidates = date_candidates("11/2/2026")
        assert candidates.day_first == date(2026, 2, 11)
        assert candidates.month_first == date(2026, 11, 2)
        assert candidates.is_ambiguous
        assert candidates.unambiguous is None

    def test_day_over_twelve_resolves_itself(self):
        candidates = date_candidates("13/11/2026")
        assert not candidates.is_ambiguous
        assert candidates.unambiguous == date(2026, 11, 13)

    def test_impossible_date_raises(self):
        with pytest.raises(DateError, match="impossible"):
            date_candidates("2026-02-30")

    def test_unrecognised_format_raises(self):
        with pytest.raises(DateError, match="unrecognised"):
            date_candidates("2 Nov 2026")

    def test_empty_raises(self):
        with pytest.raises(DateError, match="empty"):
            date_candidates("")


class TestResolveDate:
    def test_ambiguous_without_a_convention_raises(self):
        """No silent locale default: this is how inverted dates get shipped."""
        with pytest.raises(DateError, match="ambiguous date"):
            resolve_date("11/2/2026")

    def test_convention_is_applied_when_supplied(self):
        assert resolve_date("11/2/2026", day_first=False) == date(2026, 11, 2)
        assert resolve_date("11/2/2026", day_first=True) == date(2026, 2, 11)

    def test_unambiguous_ignores_the_convention(self):
        assert resolve_date("2026-11-02", day_first=True) == date(2026, 11, 2)


class TestInferDayFirst:
    """Anchoring the run sheet's convention on the instrument's own timestamp."""

    def test_month_first_row_is_detected(self):
        """MC384-10234 wrote 11/6/2026; the reader read it on 6 November."""
        assert infer_day_first("11/6/2026", date(2026, 11, 6)) is False

    def test_day_first_row_is_detected(self):
        """MC384-10235 wrote 06/11/2026 for the same read date."""
        assert infer_day_first("06/11/2026", date(2026, 11, 6)) is True

    def test_two_rows_of_the_same_file_can_use_opposite_conventions(self):
        read_date = date(2026, 11, 6)
        assert infer_day_first("11/6/2026", read_date) is False
        assert infer_day_first("06/11/2026", read_date) is True

    def test_iso_dates_need_no_inference(self):
        assert infer_day_first("2026-11-06", date(2026, 11, 6)) is None

    def test_genuine_disagreement_returns_none_for_flagging(self):
        """Neither reading matches the instrument: the records conflict."""
        assert infer_day_first("11/2/2026", date(2026, 12, 25)) is None

    def test_palindromic_date_cannot_be_resolved(self):
        """05/05/2026 reads the same either way, so it tells us nothing."""
        assert infer_day_first("05/05/2026", date(2026, 5, 5)) is None
