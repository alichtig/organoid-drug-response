"""Tests for the plate-layout parser."""
from __future__ import annotations

import pytest
from openpyxl import Workbook

from pipeline.layouts import (
    LayoutError,
    _direction_from_notes,
    _parse_fold,
    _parse_int_range,
    _parse_row_range,
    build_layout,
    canonical_layout_id,
)
from tests.conftest import CONTROLS_A, FULL_TREATMENTS_A, build_layout_sheet

HIGHEST_FIRST = (
    "Highest concentration in the FIRST column of each block (col 3 and col 13), "
    "then stepping down."
)
LOWEST_FIRST = (
    "LOWEST concentration in the first column of each block (col 2 and col 14); "
    "concentration increases left to right."
)


def make_layout(**kwargs):
    """Build a single-sheet workbook and resolve it to a PlateLayout."""
    workbook = Workbook()
    workbook.remove(workbook.active)
    options = dict(
        direction_note=HIGHEST_FIRST, treatments=FULL_TREATMENTS_A, controls=CONTROLS_A
    )
    options.update(kwargs)
    ws = build_layout_sheet(workbook, "LAYOUT-A", **options)
    return build_layout(ws, "LAYOUT-A")


class TestRangeParsing:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("3-12", list(range(3, 13))),
            ("3\u201312", list(range(3, 13))),   # en dash, as the sheet uses
            ("3\u201412", list(range(3, 13))),   # em dash
            (" 13 - 22 ", list(range(13, 23))),
            ("1", [1]),
        ],
    )
    def test_column_ranges(self, raw, expected):
        assert _parse_int_range(raw) == expected

    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("A-P", list("ABCDEFGHIJKLMNOP")),
            ("A\u2013H", list("ABCDEFGH")),
            ("I\u2013P", list("IJKLMNOP")),
            ("C", ["C"]),
        ],
    )
    def test_row_ranges(self, raw, expected):
        assert _parse_row_range(raw) == expected

    def test_reversed_range_is_rejected(self):
        with pytest.raises(LayoutError, match="reversed"):
            _parse_int_range("12\u20133")

    def test_garbage_range_is_rejected(self):
        with pytest.raises(LayoutError, match="cannot parse"):
            _parse_int_range("cols 3 to 12")


class TestDilutionFactor:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("3-fold", 3.0),       # Layout A wording
            ("3 fold", 3.0),
            ("1:3", 3.0),          # Layout B wording
            ("1:2", 2.0),          # Layout B palbociclib row
            (" 1 : 3 ", 3.0),
        ],
    )
    def test_both_spreadsheet_conventions_parse(self, raw, expected):
        assert _parse_fold(raw) == expected

    def test_unknown_wording_is_rejected(self):
        with pytest.raises(LayoutError, match="cannot parse"):
            _parse_fold("serial")


class TestDoseDirection:
    """The highest-risk inference in the whole pipeline."""

    def test_layout_a_wording_means_descending(self):
        assert _direction_from_notes([HIGHEST_FIRST], sheet="A") is False

    def test_layout_b_wording_means_ascending(self):
        assert _direction_from_notes([LOWEST_FIRST], sheet="B") is True

    def test_silence_raises_rather_than_assuming(self):
        """No default: an unstated direction must stop the pipeline."""
        with pytest.raises(LayoutError, match="refusing to guess"):
            _direction_from_notes(["10-point serial dilution."], sheet="C")

    def test_contradictory_notes_raise(self):
        with pytest.raises(LayoutError, match="both highest and lowest"):
            _direction_from_notes([HIGHEST_FIRST, LOWEST_FIRST], sheet="D")

    def test_descending_layout_puts_top_dose_in_first_column(self):
        layout = make_layout(direction_note=HIGHEST_FIRST)
        assert layout.ascending is False
        assert layout.wells["A3"].concentration_um == pytest.approx(1.0)
        assert layout.wells["A3"].dose_index == 10
        assert layout.wells["A12"].concentration_um == pytest.approx(1.0 / 3**9)
        assert layout.wells["A12"].dose_index == 1

    def test_ascending_layout_puts_top_dose_in_last_column(self):
        layout = make_layout(direction_note=LOWEST_FIRST)
        assert layout.ascending is True
        assert layout.wells["A12"].concentration_um == pytest.approx(1.0)
        assert layout.wells["A12"].dose_index == 10
        assert layout.wells["A3"].concentration_um == pytest.approx(1.0 / 3**9)
        assert layout.wells["A3"].dose_index == 1

    def test_direction_does_not_change_the_set_of_doses(self):
        """Only the column order differs between the two layouts."""
        down = make_layout(direction_note=HIGHEST_FIRST)
        up = make_layout(direction_note=LOWEST_FIRST)
        doses = lambda layout: sorted(  # noqa: E731
            w.concentration_um for w in layout.wells_for("trametinib")
        )
        assert doses(down) == pytest.approx(doses(up))


class TestCompleteness:
    def test_every_well_is_assigned(self):
        layout = make_layout()
        assert len(layout.wells) == 384

    def test_controls_and_treatments_are_classified(self):
        layout = make_layout()
        kinds: dict[str, int] = {}
        for well in layout.wells.values():
            kinds[well.content.kind] = kinds.get(well.content.kind, 0) + 1
        assert kinds == {"vehicle": 32, "positive": 32, "treatment": 320}

    def test_vehicle_control_has_no_molar_concentration(self):
        layout = make_layout()
        assert layout.wells["A1"].content.kind == "vehicle"
        assert layout.wells["A1"].concentration_um is None

    def test_unit_conversion_reaches_the_wells(self):
        """Paclitaxel top dose is 100 nM, which must land as 0.1 uM."""
        layout = make_layout()
        top = max(w.concentration_um for w in layout.wells_for("paclitaxel"))
        assert top == pytest.approx(0.1)

    def test_greek_mu_row_is_parsed(self):
        """Olaparib's unit cell uses U+03BC rather than U+00B5."""
        layout = make_layout()
        top = max(w.concentration_um for w in layout.wells_for("olaparib"))
        assert top == pytest.approx(30.0)

    def test_merged_compound_covers_both_plate_rows(self):
        layout = make_layout()
        assert layout.wells["A3"].content.canonical_name == "trametinib"
        assert layout.wells["B3"].content.canonical_name == "trametinib"

    def test_incomplete_layout_raises(self):
        short = [t for t in FULL_TREATMENTS_A if t[0] not in ("O", "P")]
        with pytest.raises(LayoutError, match="unassigned"):
            make_layout(treatments=short)


class TestConsistencyChecks:
    def test_point_count_mismatch_with_notes_raises(self):
        """Notes claim 10 points; this block spans 8 columns."""
        treatments = [
            (r, c, top, unit, dil, "3\u201310", "13\u201322")
            for (r, c, top, unit, dil, _b1, _b2) in FULL_TREATMENTS_A
        ]
        with pytest.raises(LayoutError, match="10-point series"):
            make_layout(treatments=treatments)

    def test_overlapping_assignment_raises(self):
        """A treatment block colliding with a control column must not be silent."""
        treatments = list(FULL_TREATMENTS_A)
        treatments[0] = ("A", "Trametinib", 1, "\u00b5M", "3-fold", "1\u201310", "13\u201322")
        with pytest.raises(LayoutError, match="assigned twice"):
            make_layout(treatments=treatments)

    def test_plate_map_agreement_is_reported_as_clean(self):
        plate_map = {
            f"{row}{col}": "TRA" for row in "AB" for col in list(range(3, 13)) + list(range(13, 23))
        }
        layout = make_layout(plate_map=plate_map)
        assert layout.map_disagreements == []

    def test_plate_map_disagreement_is_caught(self):
        """Someone edited the spec table but not the visual map, or vice versa."""
        plate_map = {"A3": "SOT"}  # spec says trametinib
        layout = make_layout(plate_map=plate_map)
        assert len(layout.map_disagreements) == 1
        assert "A3" in layout.map_disagreements[0]
        assert "trametinib" in layout.map_disagreements[0]


class TestLayoutIdCanonicalisation:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("LAYOUT-A", "LAYOUT-A"),       # run sheet row 10233
            ("A", "LAYOUT-A"),              # row 10234
            ("Layout A", "LAYOUT-A"),       # row 10235
            ("B", "LAYOUT-B"),              # row 10236
            ("LAYOUT-B", "LAYOUT-B"),       # row 10237
            ("layout b", "LAYOUT-B"),       # row 10238
            ("  layout-b  ", "LAYOUT-B"),
        ],
    )
    def test_run_sheet_spellings_all_canonicalise(self, raw, expected):
        assert canonical_layout_id(raw) == expected

    def test_unparseable_id_raises(self):
        with pytest.raises(LayoutError, match="cannot parse layout ID"):
            canonical_layout_id("the usual one")
