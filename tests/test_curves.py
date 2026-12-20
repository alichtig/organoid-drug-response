"""Tests for dose-response fitting and summary metrics.

Several expected values are derived by hand so the arithmetic is checked
independently of scipy.
"""
from __future__ import annotations

import math

import numpy as np
import pytest

from pipeline.curves import (
    IC50_VIABILITY_LEVEL,
    MIN_CONCENTRATIONS_FOR_FIT,
    DosePoint,
    FitStatus,
    collate_dose_points,
    fit_dose_response,
    four_parameter_logistic,
    normalised_auc,
)


def series(values: list[tuple[float, float]], n_wells: int = 4) -> list[DosePoint]:
    return [DosePoint(c, v, 1.0, n_wells) for c, v in values]


def logistic_series(
    *, ic50: float, top: float = 100.0, bottom: float = 0.0, hill: float = 1.0,
    points: int = 10, top_conc: float = 10.0, fold: float = 3.0,
) -> list[DosePoint]:
    """A clean 4PL series with known parameters, for round-trip tests."""
    out = []
    for step in range(points):
        concentration = top_conc / (fold**step)
        viability = float(
            four_parameter_logistic(
                np.array([math.log10(concentration)]), bottom, top, math.log10(ic50), hill
            )[0]
        )
        out.append(DosePoint(concentration, viability, 0.5, 4))
    return out


class TestFourParameterLogistic:
    def test_at_the_inflection_point_it_sits_midway(self):
        """With top=100 and bottom=0, x = IC50 gives 50%."""
        value = four_parameter_logistic(np.array([math.log10(1.0)]), 0.0, 100.0, 0.0, 1.0)
        assert value[0] == pytest.approx(50.0)

    def test_it_approaches_the_asymptotes(self):
        low = four_parameter_logistic(np.array([-6.0]), 10.0, 100.0, 0.0, 1.0)[0]
        high = four_parameter_logistic(np.array([6.0]), 10.0, 100.0, 0.0, 1.0)[0]
        assert low == pytest.approx(100.0, abs=0.01)
        assert high == pytest.approx(10.0, abs=0.01)

    def test_it_is_monotonically_decreasing_in_concentration(self):
        x = np.linspace(-4, 2, 50)
        y = four_parameter_logistic(x, 0.0, 100.0, 0.0, 1.0)
        assert all(np.diff(y) < 0)


class TestNormalisedAuc:
    def test_a_flat_fully_viable_curve_scores_one_hundred(self):
        points = series([(10, 100), (1, 100), (0.1, 100), (0.01, 100)])
        assert normalised_auc(points) == pytest.approx(100.0)

    def test_a_flat_dead_curve_scores_zero(self):
        points = series([(10, 0), (1, 0), (0.1, 0), (0.01, 0)])
        assert normalised_auc(points) == pytest.approx(0.0)

    def test_hand_computed_linear_ramp(self):
        """Viability 0 to 100 linear in log10 concentration over 3 decades:
        the trapezoidal mean of a straight line is its midpoint, 50."""
        points = series([(0.01, 100), (0.1, 66.6667), (1, 33.3333), (10, 0)])
        assert normalised_auc(points) == pytest.approx(50.0, abs=0.01)

    def test_lower_auc_means_more_active(self):
        active = series([(10, 5), (1, 10), (0.1, 40), (0.01, 90)])
        inactive = series([(10, 90), (1, 95), (0.1, 98), (0.01, 99)])
        assert normalised_auc(active) < normalised_auc(inactive)

    def test_it_is_scaled_by_the_log_span_so_ranges_are_comparable(self):
        """The same shape over 3 or 6 decades gives the same score."""
        narrow = series([(1, 100), (0.1, 50), (0.01, 0)])
        wide = series([(1, 100), (0.001, 50), (0.000001, 0)])
        assert normalised_auc(narrow) == pytest.approx(normalised_auc(wide))

    def test_a_single_point_has_no_area(self):
        assert normalised_auc(series([(1, 50)])) is None


class TestFittingRoundTrip:
    def test_a_clean_curve_recovers_its_ic50(self):
        points = logistic_series(ic50=0.1, hill=1.0)
        fit = fit_dose_response(model_id="M", compound="c", points=points)
        assert fit.status is FitStatus.FITTED
        assert fit.ic50_um == pytest.approx(0.1, rel=0.02)
        assert not fit.ic50_censored

    def test_it_recovers_the_hill_slope(self):
        points = logistic_series(ic50=0.1, hill=1.8)
        fit = fit_dose_response(model_id="M", compound="c", points=points)
        assert fit.hill_slope == pytest.approx(1.8, rel=0.05)

    def test_a_good_fit_has_high_r_squared(self):
        fit = fit_dose_response(
            model_id="M", compound="c", points=logistic_series(ic50=0.1)
        )
        assert fit.r_squared > 0.99

    def test_ic50_is_solved_for_fifty_percent_not_taken_from_the_inflection(self):
        """With top=90 and bottom=20, the inflection sits at 55% viability, so
        the 50% crossing is at a higher concentration than the fitted midpoint."""
        points = logistic_series(ic50=0.1, top=90.0, bottom=20.0, hill=1.0)
        fit = fit_dose_response(model_id="M", compound="c", points=points)
        predicted = four_parameter_logistic(
            np.array([math.log10(fit.ic50_um)]),
            fit.fit_bottom, fit.fit_top, math.log10(0.1), fit.hill_slope,
        )[0]
        assert predicted == pytest.approx(IC50_VIABILITY_LEVEL, abs=0.5)
        assert fit.ic50_um > 0.1


class TestHonestReporting:
    """The summaries that must not be invented."""

    def test_a_flat_curve_reports_no_ic50_but_keeps_emax_and_auc(self):
        points = series([(1, 97), (0.33, 98), (0.11, 99), (0.037, 99), (0.012, 100),
                         (0.004, 100), (0.0014, 100), (0.0005, 100)])
        fit = fit_dose_response(model_id="M", compound="osimertinib", points=points)
        assert fit.status is FitStatus.NO_EFFECT
        assert fit.ic50_um is None
        assert fit.ic50_display == "not determined"
        assert fit.emax_percent is not None
        assert fit.auc is not None
        assert any("below the" in n for n in fit.notes)

    def test_a_partial_response_is_censored_not_extrapolated(self):
        """Reaches only 60% viability at the top dose: IC50 is a bound.

        100 + (0 - 100)/(1 + D) = 60 gives D = 1.5, so an IC50 of 1.5 uM sits
        just above the 1 uM top dose -- a real response that never crosses 50%.
        """
        points = logistic_series(ic50=1.5, top=100.0, bottom=0.0, top_conc=1.0)
        fit = fit_dose_response(model_id="M", compound="trametinib", points=points)
        assert fit.status is FitStatus.CENSORED
        assert fit.ic50_censored
        assert fit.ic50_bound == ">"
        assert fit.ic50_um == pytest.approx(1.0)
        assert fit.ic50_display.startswith(">")

    def test_the_censored_bound_is_the_highest_tested_concentration(self):
        points = logistic_series(ic50=1.5, top_conc=1.0)
        fit = fit_dose_response(model_id="M", compound="c", points=points)
        assert fit.ic50_um == fit.max_concentration_um

    def test_an_already_saturated_curve_is_censored_downwards(self):
        """Below 50% viability even at the lowest dose."""
        points = series([(10, 2), (1, 3), (0.1, 5), (0.01, 8), (0.001, 12), (0.0001, 20)])
        fit = fit_dose_response(model_id="M", compound="c", points=points)
        assert fit.ic50_censored
        assert fit.ic50_bound == "<"
        assert fit.ic50_um == fit.min_concentration_um

    def test_too_few_concentrations_is_reported_not_fitted(self):
        points = series([(10, 20), (1, 80)])
        fit = fit_dose_response(model_id="M", compound="c", points=points)
        assert fit.status is FitStatus.INSUFFICIENT_DATA
        assert fit.ic50_um is None
        assert str(MIN_CONCENTRATIONS_FOR_FIT) in " ".join(fit.notes)

    def test_a_poor_fit_is_flagged_in_the_notes(self):
        noisy = series([(10, 20), (3.3, 85), (1.1, 15), (0.37, 90), (0.12, 30),
                        (0.04, 95), (0.014, 25), (0.005, 88)])
        fit = fit_dose_response(model_id="M", compound="c", points=noisy)
        assert any("fit quality is poor" in n for n in fit.notes)

    def test_a_parameter_resting_on_its_bound_is_reported(self):
        """A step-like series drives the Hill slope to its constraint."""
        step = series([(10, 2), (3.3, 2), (1.1, 2), (0.9, 99), (0.3, 99), (0.1, 99),
                       (0.03, 99), (0.01, 99)])
        fit = fit_dose_response(model_id="M", compound="c", points=step)
        assert any("converged to its constraint" in n for n in fit.notes)

    def test_emax_comes_from_observed_data_not_the_fitted_asymptote(self):
        """Fitted bottom extrapolates to infinite dose; Emax must not."""
        points = logistic_series(ic50=1.0, top=100.0, bottom=0.0, top_conc=3.0)
        fit = fit_dose_response(model_id="M", compound="c", points=points)
        observed_min = min(p.mean_viability for p in points)
        assert fit.emax_percent == pytest.approx(100.0 - observed_min)
        assert fit.emax_percent < 100.0


class TestSerialisation:
    def test_the_row_carries_the_censoring_alongside_the_number(self):
        points = logistic_series(ic50=1.5, top_conc=1.0)
        row = fit_dose_response(model_id="M", compound="c", points=points).as_row()
        assert row["ic50_censored"] is True
        assert row["ic50_bound"] == ">"
        assert row["ic50_display"].startswith(">")
        assert row["status"] == "censored"

    def test_notes_are_persisted_so_the_caveat_survives_export(self):
        points = series([(1, 98), (0.33, 99), (0.11, 99), (0.037, 100), (0.012, 100)])
        row = fit_dose_response(model_id="M", compound="c", points=points).as_row()
        assert row["notes"], "a summary without an IC50 must say why"


class FakeWell:
    """Minimal stand-in for WellResult, for collation tests."""

    def __init__(self, model_id, compound, concentration_um, viability, *,
                 plate="MC384-10233", kind="treatment", excluded=False, raw=1.0):
        self.model_id = model_id
        self.compound = compound
        self.concentration_um = concentration_um
        self.percent_viability = viability
        self.plate_barcode = plate
        self.content_kind = kind
        self.excluded = excluded
        self.raw_value = raw

    @property
    def is_usable(self):
        return self.raw_value is not None and not self.excluded


class TestCollation:
    def test_replicates_at_one_concentration_are_averaged(self):
        wells = [
            FakeWell("M", "trametinib", 1.0, v) for v in (40.0, 44.0, 48.0, 52.0)
        ]
        (points, _) = collate_dose_points(wells)[("M", "trametinib")]
        assert len(points) == 1
        assert points[0].mean_viability == pytest.approx(46.0)
        assert points[0].n_wells == 4

    def test_replicate_spread_is_retained(self):
        wells = [FakeWell("M", "c", 1.0, v) for v in (40.0, 50.0)]
        (points, _) = collate_dose_points(wells)[("M", "c")]
        assert points[0].sd_viability == pytest.approx(math.sqrt(50.0))

    def test_points_come_back_sorted_by_concentration(self):
        wells = [FakeWell("M", "c", c, 50.0) for c in (1.0, 0.01, 0.1)]
        (points, _) = collate_dose_points(wells)[("M", "c")]
        assert [p.concentration_um for p in points] == [0.01, 0.1, 1.0]

    def test_controls_and_excluded_wells_are_left_out(self):
        wells = [
            FakeWell("M", "c", 1.0, 50.0),
            FakeWell("M", "dmso", None, 100.0, kind="vehicle"),
            FakeWell("M", "c", 1.0, 10.0, excluded=True),
        ]
        (points, _) = collate_dose_points(wells)[("M", "c")]
        assert points[0].n_wells == 1
        assert points[0].mean_viability == pytest.approx(50.0)

    def test_the_contributing_plates_are_tracked(self):
        wells = [
            FakeWell("M", "c", 1.0, 50.0, plate="MC384-10233"),
            FakeWell("M", "c", 0.1, 70.0, plate="MC384-10234"),
        ]
        (_, plates) = collate_dose_points(wells)[("M", "c")]
        assert plates == {"MC384-10233", "MC384-10234"}

    def test_different_models_stay_separate(self):
        wells = [FakeWell("A", "c", 1.0, 50.0), FakeWell("B", "c", 1.0, 20.0)]
        collated = collate_dose_points(wells)
        assert set(collated) == {("A", "c"), ("B", "c")}
