"""Tests for the LumiScan 9000 export parser."""
from __future__ import annotations

from datetime import datetime

import pytest

from pipeline.reader_export import (
    ReaderExportError,
    WELLS_PER_PLATE,
    parse_reader_export,
)
from tests.conftest import build_export, build_grid


class TestShape:
    def test_single_plate_yields_384_wells(self, write_export):
        path = write_export(build_export([("MC384-10233", build_grid())]))
        (plate,) = parse_reader_export(path)
        assert len(plate.wells) == WELLS_PER_PLATE == 384

    def test_multi_plate_file_yields_one_read_per_plate(self, write_export):
        path = write_export(
            build_export(
                [
                    ("MC384-10233", build_grid(1000)),
                    ("MC384-10234", build_grid(2000)),
                    ("MC384-10235", build_grid(3000)),
                ]
            )
        )
        plates = parse_reader_export(path)
        assert [p.plate_id_raw for p in plates] == [
            "MC384-10233",
            "MC384-10234",
            "MC384-10235",
        ]
        # Values must not bleed between plate blocks.
        assert [p.value_at("A1") for p in plates] == [1000.0, 2000.0, 3000.0]

    def test_corner_wells_map_to_the_right_cells(self, write_export):
        grid = build_grid(1000, overrides={"A1": "11", "A24": "24", "P1": "161", "P24": "184"})
        path = write_export(build_export([("MC384-10233", grid)]))
        (plate,) = parse_reader_export(path)
        assert plate.value_at("A1") == 11.0
        assert plate.value_at("A24") == 24.0
        assert plate.value_at("P1") == 161.0
        assert plate.value_at("P24") == 184.0


class TestUnusualValues:
    """The reader writes tokens for wells it could not measure."""

    @pytest.mark.parametrize(
        "token,expected_flag",
        [
            ("OVRFLW", "overflow"),
            ("OVERFLOW", "overflow"),
            ("SATURATED", "overflow"),
            ("-", "not_read"),
            ("NA", "not_read"),
            ("N/A", "not_read"),
        ],
    )
    def test_known_tokens_become_flags_not_numbers(self, write_export, token, expected_flag):
        grid = build_grid(1000, overrides={"F17": token})
        path = write_export(build_export([("MC384-10233", grid)]))
        (plate,) = parse_reader_export(path)
        well = next(w for w in plate.wells if w.well_id == "F17")
        assert well.value is None, "a non-numeric token must not become a number"
        assert well.flag == expected_flag
        assert well.raw_token == token

    def test_unmeasured_well_is_not_silently_zero(self, write_export):
        """Coercing OVRFLW to 0.0 would read downstream as complete cell kill."""
        grid = build_grid(1000, overrides={"F17": "OVRFLW"})
        path = write_export(build_export([("MC384-10233", grid)]))
        (plate,) = parse_reader_export(path)
        assert plate.value_at("F17") is None
        assert plate.value_at("F17") != 0.0

    def test_unrecognised_token_is_surfaced_not_dropped(self, write_export):
        grid = build_grid(1000, overrides={"B2": "???"})
        path = write_export(build_export([("MC384-10233", grid)]))
        (plate,) = parse_reader_export(path)
        well = next(w for w in plate.wells if w.well_id == "B2")
        assert well.flag == "unparsed"
        assert well.raw_token == "???"
        # Still counted, so well totals stay at 384.
        assert len(plate.wells) == 384

    def test_flagged_wells_are_listed(self, write_export):
        grid = build_grid(1000, overrides={"F17": "OVRFLW", "F18": "OVRFLW", "K7": "-"})
        path = write_export(build_export([("MC384-10233", grid)]))
        (plate,) = parse_reader_export(path)
        assert {w.well_id for w in plate.flagged_wells} == {"F17", "F18", "K7"}


class TestMetadata:
    def test_plate_and_session_timestamps_both_parse(self, write_export):
        path = write_export(build_export([("MC384-10233", build_grid())]))
        (plate,) = parse_reader_export(path)
        # Plate headers are MM/DD/YYYY; session headers are ISO. Both must work.
        assert plate.read_time == datetime(2026, 11, 6, 14, 1, 47)
        assert plate.session_start == datetime(2026, 11, 6, 14, 2, 11)

    def test_session_metadata_is_attached_to_every_plate(self, write_export):
        path = write_export(
            build_export([("MC384-10233", build_grid()), ("MC384-10234", build_grid())])
        )
        plates = parse_reader_export(path)
        assert all(p.session_operator == "jkim" for p in plates)
        assert all(p.instrument_serial == "LS9-00412" for p in plates)

    def test_chamber_temp_is_numeric(self, write_export):
        path = write_export(build_export([("MC384-10233", build_grid())]))
        (plate,) = parse_reader_export(path)
        assert plate.chamber_temp_c == pytest.approx(23.9)


class TestMalformedInput:
    """Partial data is worse than no data: these must raise, not return."""

    def test_short_row_raises(self, write_export):
        grid = build_grid()
        broken = grid.replace("\t".join(["1000"] * 24), "\t".join(["1000"] * 23), 1)
        path = write_export(build_export([("MC384-10233", broken)]))
        with pytest.raises(ReaderExportError, match="columns"):
            parse_reader_export(path)

    def test_missing_row_raises(self, write_export):
        grid = "\n".join(line for line in build_grid().splitlines() if not line.startswith("H\t"))
        path = write_export(build_export([("MC384-10233", grid)]))
        with pytest.raises(ReaderExportError, match="missing row"):
            parse_reader_export(path)

    def test_plate_without_id_raises(self, write_export):
        content = build_export([("MC384-10233", build_grid())]).replace(
            "Plate ID: MC384-10233\n", ""
        )
        path = write_export(content)
        with pytest.raises(ReaderExportError, match="Plate ID"):
            parse_reader_export(path)

    def test_declared_plate_count_mismatch_raises(self, write_export):
        """A truncated download must fail loudly, not load half a session."""
        content = build_export([("MC384-10233", build_grid())]).replace(
            "[Plate 1 of 1]", "[Plate 1 of 2]"
        )
        path = write_export(content)
        with pytest.raises(ReaderExportError, match="declares 2 plates"):
            parse_reader_export(path)

    def test_file_with_no_plates_raises(self, write_export):
        path = write_export("LumiScan 9000 Data Export\nOperator: jkim\n")
        with pytest.raises(ReaderExportError, match="no plate blocks"):
            parse_reader_export(path)
