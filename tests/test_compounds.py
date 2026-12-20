"""Tests for compound name canonicalisation."""
from __future__ import annotations

import pytest

from pipeline.compounds import UnknownCompoundError, canonicalise


class TestRealSpellingsFromTheLayoutSheet:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("Trametinb", "trametinib"),        # typo, Layout A row 11
            ("Trametinib", "trametinib"),       # correct, Layout B row 14
            ("Gemcitabine ", "gemcitabine"),    # trailing space, Layout A row 15
            ("osimertinib", "osimertinib"),     # lowercase, Layout A row 25
            ("Sotorasib", "sotorasib"),
            ("Oxaliplatin", "oxaliplatin"),
            ("Paclitaxel", "paclitaxel"),
            ("Olaparib", "olaparib"),
            ("Cisplatin", "cisplatin"),
            ("SN38", "sn-38"),
            ("Alpelisib", "alpelisib"),
            ("Palbociclib", "palbociclib"),
            ("Docetaxel", "docetaxel"),
        ],
    )
    def test_names_canonicalise(self, raw, expected):
        assert canonicalise(raw).canonical_name == expected

    def test_5fu_and_5_fluorouracil_are_the_same_compound(self):
        """Layout A says '5-FU', Layout B says '5-Fluorouracil'.

        If these stayed distinct, one drug's results would split into two
        unrelated dose-response entries across the two layouts.
        """
        assert canonicalise("5-FU").canonical_name == canonicalise("5-Fluorouracil").canonical_name

    def test_plate_map_abbreviations_match_the_spec_table(self):
        """The visual plate map uses three-letter codes for the same drugs."""
        assert canonicalise("TRA").canonical_name == canonicalise("Trametinib").canonical_name
        assert canonicalise("5FU").canonical_name == canonicalise("5-Fluorouracil").canonical_name
        assert canonicalise("OSI").canonical_name == canonicalise("osimertinib").canonical_name

    def test_raw_name_is_preserved_for_audit(self):
        assert canonicalise("Trametinb").raw_name == "Trametinb"


class TestControls:
    @pytest.mark.parametrize(
        "raw,kind",
        [
            ("DMSO (vehicle)", "vehicle"),
            ("DMSO", "vehicle"),
            ("Staurosporine (kill control)", "positive"),
            ("Staurosporine", "positive"),
            ("STS", "positive"),
            ("Media only (no cells)", "media_only"),
            ("media", "media_only"),
        ],
    )
    def test_controls_are_classified_not_treated_as_drugs(self, raw, kind):
        content = canonicalise(raw)
        assert content.kind == kind
        assert not content.is_treatment

    def test_vehicle_and_positive_count_as_controls(self):
        assert canonicalise("DMSO").is_control
        assert canonicalise("Staurosporine").is_control

    def test_media_only_is_not_a_normalisation_control(self):
        """Media-only wells are background, not 0% or 100% viability anchors."""
        assert not canonicalise("Media only (no cells)").is_control


class TestUnknownNames:
    def test_unknown_compound_raises_with_a_pointer_to_the_fix(self):
        with pytest.raises(UnknownCompoundError, match="COMPOUND_ALIASES"):
            canonicalise("Erlotinib")

    def test_near_miss_is_not_fuzzy_matched(self):
        """'Sotorasib' and 'Sorafenib' are different drugs with similar names.

        Fuzzy matching would silently merge them; we require an explicit alias.
        """
        with pytest.raises(UnknownCompoundError):
            canonicalise("Sorafenib")

    def test_empty_name_raises(self):
        with pytest.raises(UnknownCompoundError, match="empty"):
            canonicalise("   ")


class TestControlCanonicalNames:
    """Control wells need clean canonical names, not folded lookup keys."""

    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("Media only (no cells)", "media"),
            ("media", "media"),
            ("DMSO (vehicle)", "dmso"),
            ("Staurosporine (kill control)", "staurosporine"),
        ],
    )
    def test_control_canonical_name_is_clean(self, raw, expected):
        assert canonicalise(raw).canonical_name == expected
