"""Tests for QC metrics and the pass/fail rule.

Several expected values are computed by hand in the test body so the arithmetic
is checked independently of the implementation, as docs/ai_policy.md asks.
"""
from __future__ import annotations

import pytest

from pipeline.qc import (
    MAX_VEHICLE_CV_PERCENT,
    MIN_Z_PRIME,
    QCStatus,
    assess,
    coefficient_of_variation,
    percent_viability,
    z_prime,
)


class TestZPrimeArithmetic:
    def test_hand_computed_value(self):
        """Z' = 1 - 3(5 + 2) / |100 - 10| = 1 - 21/90 = 0.766666..."""
        assert z_prime(100.0, 5.0, 10.0, 2.0) == pytest.approx(1 - 21 / 90)

    def test_zero_spread_gives_one(self):
        """Perfect controls: 1 - 0/90 = 1.0"""
        assert z_prime(100.0, 0.0, 10.0, 0.0) == 1.0

    def test_wide_spread_can_go_negative(self):
        """1 - 3(20 + 20)/90 = 1 - 120/90 = -0.3333..."""
        assert z_prime(100.0, 20.0, 10.0, 20.0) == pytest.approx(1 - 120 / 90)

    def test_coincident_means_are_undefined_not_zero(self):
        assert z_prime(100.0, 5.0, 100.0, 5.0) is None

    def test_is_symmetric_in_the_control_means(self):
        """The reason a rotated plate passes: Z' uses |mean_v - mean_p|.

        Swapping the two control means leaves the statistic unchanged, which is
        why control polarity has to be checked separately.
        """
        upright = z_prime(100.0, 5.0, 10.0, 2.0)
        inverted = z_prime(10.0, 2.0, 100.0, 5.0)
        assert upright == inverted


class TestCoefficientOfVariation:
    def test_hand_computed_value(self):
        """values [8, 9, 10, 11, 12]: mean 10, sample sd sqrt(10/4) = 1.5811,
        CV = 15.811%"""
        assert coefficient_of_variation([8, 9, 10, 11, 12]) == pytest.approx(
            100 * (10 / 4) ** 0.5 / 10
        )

    def test_identical_values_give_zero(self):
        assert coefficient_of_variation([5.0] * 6) == 0.0

    def test_single_value_is_undefined(self):
        assert coefficient_of_variation([5.0]) is None

    def test_zero_mean_is_undefined(self):
        assert coefficient_of_variation([-1.0, 1.0]) is None


class TestPercentViability:
    def test_vehicle_level_is_one_hundred(self):
        assert percent_viability(100.0, vehicle_mean=100.0, positive_mean=10.0) == 100.0

    def test_positive_control_level_is_zero(self):
        assert percent_viability(10.0, vehicle_mean=100.0, positive_mean=10.0) == 0.0

    def test_hand_computed_midpoint(self):
        """100 * (55 - 10) / (100 - 10) = 100 * 45/90 = 50%"""
        assert percent_viability(55.0, vehicle_mean=100.0, positive_mean=10.0) == 50.0

    def test_values_above_one_hundred_are_not_clipped(self):
        """A well brighter than the vehicle mean is real control variability."""
        assert percent_viability(145.0, vehicle_mean=100.0, positive_mean=10.0) == 150.0

    def test_values_below_zero_are_not_clipped(self):
        assert percent_viability(1.0, vehicle_mean=100.0, positive_mean=10.0) < 0

    def test_degenerate_window_returns_none(self):
        assert percent_viability(50.0, vehicle_mean=100.0, positive_mean=100.0) is None


def controls(mean: float, spread: float, n: int = 16) -> list[float]:
    """n values centred on ``mean``, alternating +/- spread."""
    return [mean + (spread if i % 2 else -spread) for i in range(n)]


class TestPassFailRule:
    def test_clean_plate_passes(self):
        metrics = assess(vehicle=controls(200_000, 2_000), positive=controls(5_000, 100))
        assert metrics.status is QCStatus.PASS
        assert metrics.failures == ()
        assert metrics.passed

    def test_low_z_prime_fails(self):
        metrics = assess(
            vehicle=controls(200_000, 40_000), positive=controls(5_000, 2_000)
        )
        assert metrics.status is QCStatus.FAIL
        assert any("Z'" in f for f in metrics.failures)
        assert metrics.z_prime < MIN_Z_PRIME

    def test_high_vehicle_cv_fails(self):
        metrics = assess(
            vehicle=controls(200_000, 60_000), positive=controls(5_000, 100)
        )
        assert any("CV" in f for f in metrics.failures)
        assert metrics.vehicle_cv_percent > MAX_VEHICLE_CV_PERCENT

    def test_too_few_controls_fails(self):
        metrics = assess(vehicle=[200_000, 201_000], positive=controls(5_000, 100))
        assert any("vehicle control wells" in f for f in metrics.failures)

    def test_narrow_signal_window_fails(self):
        metrics = assess(vehicle=controls(10_000, 100), positive=controls(8_000, 100))
        assert any("signal window" in f for f in metrics.failures)

    def test_extra_failures_from_a_bench_note_are_included(self):
        metrics = assess(
            vehicle=controls(200_000, 2_000),
            positive=controls(5_000, 100),
            extra_failures=("BN-006: reagent dispensing was unreliable",),
        )
        assert metrics.status is QCStatus.FAIL
        assert any("BN-006" in f for f in metrics.failures)


class TestControlPolarity:
    """The check that catches a plate read upside down."""

    def test_inverted_controls_fail_even_with_an_excellent_z_prime(self):
        inverted = assess(vehicle=controls(5_000, 100), positive=controls(200_000, 2_000))
        assert inverted.status is QCStatus.FAIL
        assert any("polarity" in f for f in inverted.failures)
        assert inverted.polarity_correct is False

    def test_z_prime_alone_would_have_passed_the_inverted_plate(self):
        """Demonstrates why polarity is a separate check, not a derived one."""
        upright = assess(vehicle=controls(200_000, 2_000), positive=controls(5_000, 100))
        inverted = assess(vehicle=controls(5_000, 100), positive=controls(200_000, 2_000))
        assert inverted.z_prime == pytest.approx(upright.z_prime)
        assert inverted.z_prime > MIN_Z_PRIME
        assert upright.passed and not inverted.passed

    def test_polarity_is_unknown_without_controls(self):
        assert assess(vehicle=[], positive=[]).polarity_correct is None


class TestWarnings:
    def test_media_above_positive_control_warns_but_does_not_fail(self):
        metrics = assess(
            vehicle=controls(200_000, 2_000),
            positive=controls(5_000, 100),
            media=[9_000.0] * 8,
        )
        assert metrics.status is QCStatus.PASS
        assert any("media-only background" in w for w in metrics.warnings)

    def test_exclusions_are_noted_without_failing_the_plate(self):
        metrics = assess(
            vehicle=controls(200_000, 2_000),
            positive=controls(5_000, 100),
            excluded_wells=24,
        )
        assert metrics.passed
        assert any("24 wells excluded" in w for w in metrics.warnings)

    def test_metrics_serialise_for_the_database(self):
        row = assess(vehicle=controls(200_000, 2_000), positive=controls(5_000, 100)).as_row()
        assert row["status"] == "pass"
        assert isinstance(row["z_prime"], float)
        assert row["failure_reasons"] == ""
