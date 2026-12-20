"""Tests for concentration parsing and dilution series generation."""
from __future__ import annotations

import pytest

from pipeline.units import (
    Concentration,
    UnitError,
    dilution_series,
    normalise_unit,
    parse_concentration,
)

MICRO_SIGN = "\u00b5M"   # U+00B5, what most keyboards and Excel produce
GREEK_MU = "\u03bcM"     # U+03BC, what appears in Layout A row 23


class TestUnitNormalisation:
    def test_the_two_mu_characters_are_not_the_same_codepoint(self):
        """Guard the premise: if these were equal the bug could not occur."""
        assert MICRO_SIGN != GREEK_MU

    def test_both_mu_characters_normalise_to_one_key(self):
        assert normalise_unit(MICRO_SIGN) == normalise_unit(GREEK_MU) == "um"

    def test_ascii_u_matches_the_mu_forms(self):
        assert normalise_unit("uM") == normalise_unit(MICRO_SIGN)

    def test_case_and_whitespace_are_ignored(self):
        assert normalise_unit("  NM ") == "nm"
        assert normalise_unit("% v/v") == "%v/v"


class TestConversion:
    @pytest.mark.parametrize(
        "value,unit,expected_um",
        [
            (1, "uM", 1.0),
            (1, MICRO_SIGN, 1.0),
            (1, GREEK_MU, 1.0),
            (1000, "nM", 1.0),
            (100, "nM", 0.1),
            (1, "mM", 1000.0),
        ],
    )
    def test_molar_units_convert_to_micromolar(self, value, unit, expected_um):
        assert parse_concentration(value, unit).to_um() == pytest.approx(expected_um)

    def test_layout_a_osimertinib_1000_nm_equals_1_um(self):
        """Layout A states osimertinib top dose as 1000 nM; other rows use uM."""
        assert parse_concentration(1000, "nM").to_um() == pytest.approx(1.0)

    def test_percent_vehicle_has_no_molar_value(self):
        """DMSO at 0.1 % v/v must not be given an invented molar concentration."""
        assert parse_concentration(0.1, "% v/v").to_um() is None

    def test_unknown_unit_raises_rather_than_defaulting(self):
        with pytest.raises(UnitError, match="unrecognised unit"):
            parse_concentration(1, "mg/mL").to_um()

    def test_empty_value_raises(self):
        with pytest.raises(UnitError, match="empty"):
            parse_concentration("", "uM")

    def test_non_numeric_value_raises(self):
        with pytest.raises(UnitError, match="not numeric"):
            parse_concentration("ten", "uM")

    def test_raw_text_is_preserved(self):
        conc = parse_concentration(30, GREEK_MU)
        assert "30" in conc.raw_text and "M" in conc.raw_text


class TestDilutionSeries:
    def test_descending_series_starts_at_the_top_dose(self):
        series = dilution_series(1.0, points=10, fold=3, ascending=False)
        assert len(series) == 10
        assert series[0] == pytest.approx(1.0)
        assert series[-1] == pytest.approx(1.0 / 3**9)

    def test_ascending_series_ends_at_the_top_dose(self):
        series = dilution_series(1.0, points=10, fold=3, ascending=True)
        assert series[-1] == pytest.approx(1.0)
        assert series[0] == pytest.approx(1.0 / 3**9)

    def test_direction_reverses_the_same_values(self):
        """Layout A and Layout B differ only in order, not in the doses used."""
        down = dilution_series(10.0, points=10, fold=3, ascending=False)
        up = dilution_series(10.0, points=10, fold=3, ascending=True)
        assert down == list(reversed(up))

    def test_hand_computed_three_fold_steps(self):
        series = dilution_series(10.0, points=4, fold=3, ascending=False)
        assert series == pytest.approx([10.0, 10 / 3, 10 / 9, 10 / 27])

    def test_two_fold_series_for_palbociclib(self):
        """Layout B row I uses 1:2, every other row 1:3."""
        series = dilution_series(10.0, points=4, fold=2, ascending=True)
        assert series == pytest.approx([1.25, 2.5, 5.0, 10.0])

    def test_single_fold_is_rejected(self):
        with pytest.raises(ValueError, match="fold"):
            dilution_series(1.0, points=10, fold=1, ascending=False)
