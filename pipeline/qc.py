"""Plate-level quality control metrics and the pass/fail rule.

Metrics are computed from each plate's own control wells, after excluded wells
have been removed (see ``annotations/bench_notes.toml``).

The rule combines four independent checks, because no single metric catches
everything this data does wrong:

* **Z'-factor** -- separation between the vehicle and positive controls,
  accounting for their spread. The standard high-throughput screening threshold
  is 0.5; below that, the assay window does not reliably distinguish a
  responding well from a non-responding one.
* **Vehicle CV** -- dispersion among the wells that define 100% viability. A
  noisy denominator propagates into every normalised value on the plate.
* **Control polarity** -- vehicle signal must exceed positive-control signal.
  This is the check that catches a plate read upside down, and it is deliberately
  separate from Z': because Z' is computed from the *absolute* difference between
  control means, a 180-degree rotation leaves it unchanged. Plate MC384-10235
  scores Z' = 0.775 both before and after its rotation correction.
* **Control count** -- enough surviving control wells to compute the above at
  all.

A plate that fails is reported with its metrics and its reasons, not suppressed.
"""

from __future__ import annotations

import math
import statistics as stats
from dataclasses import dataclass, field
from enum import StrEnum

#: Z'-factor at or above which the assay window is considered adequate.
#: 0.5 is the conventional screening threshold (Zhang, Chung & Oldenburg 1999).
MIN_Z_PRIME: float = 0.5

#: Maximum acceptable coefficient of variation among vehicle control wells, in
#: percent. 20% is a common plate-acceptance limit for cell-based assays.
MAX_VEHICLE_CV_PERCENT: float = 20.0

#: Minimum vehicle-to-positive signal ratio for a usable assay window.
MIN_SIGNAL_WINDOW: float = 3.0

#: Fewest control wells of each kind needed to compute dispersion at all.
MIN_CONTROL_WELLS: int = 4


class QCStatus(StrEnum):
    PASS = "pass"
    FAIL = "fail"


@dataclass(frozen=True)
class QCMetrics:
    """Quality metrics for one plate read."""

    vehicle_n: int
    positive_n: int
    vehicle_mean: float | None
    vehicle_sd: float | None
    vehicle_cv_percent: float | None
    positive_mean: float | None
    positive_sd: float | None
    z_prime: float | None
    signal_window: float | None
    media_mean: float | None
    excluded_wells: int
    flagged_wells: int
    status: QCStatus
    failures: tuple[str, ...] = ()
    warnings: tuple[str, ...] = field(default=())

    @property
    def passed(self) -> bool:
        return self.status is QCStatus.PASS

    @property
    def polarity_correct(self) -> bool | None:
        if self.vehicle_mean is None or self.positive_mean is None:
            return None
        return self.vehicle_mean > self.positive_mean

    def as_row(self) -> dict[str, object]:
        return {
            "vehicle_n": self.vehicle_n,
            "positive_n": self.positive_n,
            "vehicle_mean": self.vehicle_mean,
            "vehicle_sd": self.vehicle_sd,
            "vehicle_cv_percent": self.vehicle_cv_percent,
            "positive_mean": self.positive_mean,
            "positive_sd": self.positive_sd,
            "z_prime": self.z_prime,
            "signal_window": self.signal_window,
            "media_mean": self.media_mean,
            "excluded_wells": self.excluded_wells,
            "flagged_wells": self.flagged_wells,
            "status": str(self.status),
            "failure_reasons": "; ".join(self.failures),
            "warnings": "; ".join(self.warnings),
        }


def z_prime(
    vehicle_mean: float, vehicle_sd: float, positive_mean: float, positive_sd: float
) -> float | None:
    """Z'-factor: ``1 - 3(sd_v + sd_p) / |mean_v - mean_p|``.

    Returns ``None`` when the control means coincide, where the statistic is
    undefined rather than zero.
    """
    separation = abs(vehicle_mean - positive_mean)
    if separation == 0:
        return None
    return 1.0 - (3.0 * (vehicle_sd + positive_sd)) / separation


def coefficient_of_variation(values: list[float]) -> float | None:
    """Sample CV as a percentage, or ``None`` if it cannot be computed."""
    if len(values) < 2:
        return None
    mean = stats.fmean(values)
    if mean == 0:
        return None
    return 100.0 * stats.stdev(values) / mean


def assess(
    *,
    vehicle: list[float],
    positive: list[float],
    media: list[float] | None = None,
    excluded_wells: int = 0,
    flagged_wells: int = 0,
    extra_failures: tuple[str, ...] = (),
    extra_warnings: tuple[str, ...] = (),
) -> QCMetrics:
    """Compute metrics and apply the pass/fail rule to one plate read.

    ``extra_failures`` lets a caller add plate-specific reasons -- for example a
    bench note recording that reagent dispensing was unreliable -- without
    changing the arithmetic.
    """
    media = media or []
    failures: list[str] = list(extra_failures)
    warnings: list[str] = list(extra_warnings)

    vehicle_mean = stats.fmean(vehicle) if vehicle else None
    positive_mean = stats.fmean(positive) if positive else None
    vehicle_sd = stats.stdev(vehicle) if len(vehicle) > 1 else None
    positive_sd = stats.stdev(positive) if len(positive) > 1 else None
    vehicle_cv = coefficient_of_variation(vehicle)
    media_mean = stats.fmean(media) if media else None

    # --- control sufficiency ---
    if len(vehicle) < MIN_CONTROL_WELLS:
        failures.append(
            f"only {len(vehicle)} usable vehicle control wells "
            f"(minimum {MIN_CONTROL_WELLS})"
        )
    if len(positive) < MIN_CONTROL_WELLS:
        failures.append(
            f"only {len(positive)} usable positive control wells "
            f"(minimum {MIN_CONTROL_WELLS})"
        )

    # --- polarity, checked independently of Z' (see module docstring) ---
    if vehicle_mean is not None and positive_mean is not None:
        if vehicle_mean <= positive_mean:
            failures.append(
                f"control polarity is inverted: vehicle mean {vehicle_mean:,.0f} RLU is not "
                f"above positive control mean {positive_mean:,.0f} RLU, which indicates the "
                "plate was read in the wrong orientation or the controls were swapped"
            )

    # --- separation and dispersion ---
    score: float | None = None
    if None not in (vehicle_mean, positive_mean, vehicle_sd, positive_sd):
        score = z_prime(vehicle_mean, vehicle_sd, positive_mean, positive_sd)  # type: ignore[arg-type]
        if score is None:
            failures.append("control means coincide, so Z' is undefined")
        elif score < MIN_Z_PRIME:
            failures.append(f"Z' {score:.3f} is below the {MIN_Z_PRIME} threshold")

    if vehicle_cv is not None and vehicle_cv > MAX_VEHICLE_CV_PERCENT:
        failures.append(
            f"vehicle control CV {vehicle_cv:.1f}% exceeds "
            f"{MAX_VEHICLE_CV_PERCENT:.0f}%"
        )

    window: float | None = None
    if vehicle_mean is not None and positive_mean not in (None, 0):
        window = vehicle_mean / positive_mean  # type: ignore[operator]
        if window < MIN_SIGNAL_WINDOW and vehicle_mean > positive_mean:
            failures.append(
                f"signal window {window:.1f}x is below {MIN_SIGNAL_WINDOW:.0f}x"
            )

    # --- advisory, not disqualifying ---
    if media_mean is not None and positive_mean is not None and media_mean > positive_mean:
        warnings.append(
            f"media-only background {media_mean:,.0f} RLU exceeds the positive control "
            f"mean {positive_mean:,.0f} RLU"
        )
    if excluded_wells:
        warnings.append(f"{excluded_wells} wells excluded before computing metrics")
    if flagged_wells:
        warnings.append(f"{flagged_wells} wells carry a reader flag")

    return QCMetrics(
        vehicle_n=len(vehicle),
        positive_n=len(positive),
        vehicle_mean=vehicle_mean,
        vehicle_sd=vehicle_sd,
        vehicle_cv_percent=vehicle_cv,
        positive_mean=positive_mean,
        positive_sd=positive_sd,
        z_prime=score,
        signal_window=window,
        media_mean=media_mean,
        excluded_wells=excluded_wells,
        flagged_wells=flagged_wells,
        status=QCStatus.FAIL if failures else QCStatus.PASS,
        failures=tuple(failures),
        warnings=tuple(warnings),
    )


def percent_viability(
    raw_value: float, *, vehicle_mean: float, positive_mean: float
) -> float | None:
    """Normalise one well to percent viability using both plate controls.

    ``100 * (x - positive_mean) / (vehicle_mean - positive_mean)``

    The vehicle control defines 100% and the positive control 0%, as documented
    in ``docs/data_guide.md``. Values are not clipped to [0, 100]: a well above
    100% or slightly below 0% is real information about control variability, and
    clipping would hide it while biasing any curve fitted through it.

    Returns ``None`` when the control window is degenerate.
    """
    window = vehicle_mean - positive_mean
    if window == 0 or math.isnan(window):
        return None
    return 100.0 * (raw_value - positive_mean) / window
