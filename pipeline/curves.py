"""Dose-response curve fitting and summary metrics.

A four-parameter logistic is fitted to percent viability against log10
concentration, and three summaries are reported per model x compound: IC50,
Emax and AUC.

Every one of those can be meaningless for a given curve, so each is reported
with an explicit status rather than as a bare number:

* **IC50** is the concentration at which *fitted* viability crosses 50%. If the
  curve never crosses 50% within the tested range, the value is **censored** and
  reported as a bound (``> 1 uM``) with ``ic50_censored = True``, never as an
  extrapolated point estimate. Extrapolating a logistic beyond its data is how a
  compound that was never shown to work acquires a precise-looking potency.
* **Emax** is the largest *observed* effect: ``100 - min(mean viability)`` across
  the tested concentrations, in percent inhibition. Taken from the data rather
  than the fitted asymptote, because a fitted bottom is an extrapolation to
  infinite dose.
* **AUC** is the trapezoidal area under observed mean viability against log10
  concentration, divided by the log-concentration span, on a 0-100 scale. 100
  means full viability at every dose (no effect); 0 means complete kill at every
  dose. It is computed from observed means, not the fitted curve, so it stays
  meaningful when the fit is poor -- which is exactly when a summary is most
  likely to be over-read.

Concentrations are equally spaced in log10 space (serial dilutions), so
trapezoidal integration in that space weights each dilution step equally.
"""

from __future__ import annotations

import math
import statistics as stats
from collections import defaultdict
from dataclasses import dataclass, field
from enum import StrEnum

import numpy as np
from scipy.optimize import curve_fit

#: Minimum distinct concentrations needed to attempt a four-parameter fit.
MIN_CONCENTRATIONS_FOR_FIT: int = 4

#: Below this observed maximum effect (percent inhibition), a curve is treated
#: as showing no meaningful response and no IC50 is reported.
MIN_EMAX_FOR_IC50: float = 25.0

#: Viability level that defines IC50, on the normalised 0-100 scale.
IC50_VIABILITY_LEVEL: float = 50.0


class FitStatus(StrEnum):
    FITTED = "fitted"
    CENSORED = "censored"                  # fitted, but IC50 outside tested range
    NO_EFFECT = "no_effect"                # observed response too small to fit meaningfully
    INSUFFICIENT_DATA = "insufficient_data"
    FIT_FAILED = "fit_failed"


@dataclass(frozen=True)
class DosePoint:
    """Mean viability at one concentration, with its replicate spread."""

    concentration_um: float
    mean_viability: float
    sd_viability: float | None
    n_wells: int


@dataclass(frozen=True)
class DoseResponseFit:
    """Summary of one model x compound dose-response relationship."""

    model_id: str
    compound: str
    status: FitStatus
    n_concentrations: int
    n_wells: int
    min_concentration_um: float | None
    max_concentration_um: float | None
    ic50_um: float | None
    ic50_censored: bool
    ic50_bound: str              # "", ">", or "<"
    emax_percent: float | None
    auc: float | None
    hill_slope: float | None
    fit_top: float | None
    fit_bottom: float | None
    r_squared: float | None
    plates: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    points: tuple[DosePoint, ...] = field(default=(), compare=False)

    @property
    def ic50_display(self) -> str:
        """Human-readable IC50, carrying its censoring."""
        if self.ic50_um is None:
            return "not determined"
        return f"{self.ic50_bound}{self.ic50_um:.4g} uM".strip()

    def as_row(self) -> dict[str, object]:
        return {
            "model_id": self.model_id,
            "compound": self.compound,
            "status": str(self.status),
            "n_concentrations": self.n_concentrations,
            "n_wells": self.n_wells,
            "min_concentration_um": self.min_concentration_um,
            "max_concentration_um": self.max_concentration_um,
            "ic50_um": self.ic50_um,
            "ic50_censored": self.ic50_censored,
            "ic50_bound": self.ic50_bound,
            "ic50_display": self.ic50_display,
            "emax_percent": self.emax_percent,
            "auc": self.auc,
            "hill_slope": self.hill_slope,
            "fit_top": self.fit_top,
            "fit_bottom": self.fit_bottom,
            "r_squared": self.r_squared,
            "plates": ",".join(self.plates),
            "notes": "; ".join(self.notes),
        }


def four_parameter_logistic(
    log_concentration: np.ndarray, bottom: float, top: float, log_ic50: float, hill: float
) -> np.ndarray:
    """4PL in log10 concentration space, oriented for viability.

    ``top + (bottom - top) / (1 + 10 ** ((log_ic50 - x) * hill))``

    ``top`` is the low-dose plateau (near 100% viability) and ``bottom`` the
    high-dose plateau (near 0%), so the curve *decreases* with concentration.
    Getting this orientation the wrong way round still fits the data -- the
    optimiser simply swaps the two asymptotes -- but it inverts the IC50 solve
    below, so the convention is asserted by tests rather than left implicit.

    Fitting in log space keeps the parameters on comparable scales and matches
    the geometry of a serial dilution, where points are evenly spaced in log.
    """
    return top + (bottom - top) / (1.0 + 10.0 ** ((log_ic50 - log_concentration) * hill))


def normalised_auc(points: list[DosePoint]) -> float | None:
    """Trapezoidal AUC of viability against log10 concentration, scaled 0-100.

    Divided by the log-concentration span so curves with different dilution
    ranges stay comparable. 100 = no effect at any dose, 0 = complete kill.
    """
    if len(points) < 2:
        return None
    ordered = sorted(points, key=lambda p: p.concentration_um)
    log_x = [math.log10(p.concentration_um) for p in ordered]
    y = [p.mean_viability for p in ordered]
    span = log_x[-1] - log_x[0]
    if span <= 0:
        return None
    area = float(np.trapezoid(y, log_x)) if hasattr(np, "trapezoid") else float(np.trapz(y, log_x))
    return area / span


def _r_squared(observed: np.ndarray, predicted: np.ndarray) -> float | None:
    residual = float(np.sum((observed - predicted) ** 2))
    total = float(np.sum((observed - np.mean(observed)) ** 2))
    if total == 0:
        return None
    return 1.0 - residual / total


def fit_dose_response(
    *,
    model_id: str,
    compound: str,
    points: list[DosePoint],
    plates: tuple[str, ...] = (),
) -> DoseResponseFit:
    """Fit one model x compound series and summarise it honestly."""
    notes: list[str] = []
    usable = [p for p in points if p.concentration_um and p.concentration_um > 0]
    n_wells = sum(p.n_wells for p in usable)

    def build(
        status: FitStatus,
        *,
        ic50: float | None = None,
        censored: bool = False,
        bound: str = "",
        hill: float | None = None,
        top: float | None = None,
        bottom: float | None = None,
        r2: float | None = None,
    ) -> DoseResponseFit:
        return DoseResponseFit(
            model_id=model_id,
            compound=compound,
            status=status,
            n_concentrations=len(usable),
            n_wells=n_wells,
            min_concentration_um=min((p.concentration_um for p in usable), default=None),
            max_concentration_um=max((p.concentration_um for p in usable), default=None),
            ic50_um=ic50,
            ic50_censored=censored,
            ic50_bound=bound,
            emax_percent=(
                100.0 - min(p.mean_viability for p in usable) if usable else None
            ),
            auc=normalised_auc(usable),
            hill_slope=hill,
            fit_top=top,
            fit_bottom=bottom,
            r_squared=r2,
            plates=plates,
            notes=tuple(notes),
            points=tuple(sorted(usable, key=lambda p: p.concentration_um)),
        )

    if len(usable) < MIN_CONCENTRATIONS_FOR_FIT:
        notes.append(
            f"only {len(usable)} usable concentrations; "
            f"{MIN_CONCENTRATIONS_FOR_FIT} needed to fit a four-parameter curve"
        )
        return build(FitStatus.INSUFFICIENT_DATA)

    emax = 100.0 - min(p.mean_viability for p in usable)
    if emax < MIN_EMAX_FOR_IC50:
        notes.append(
            f"maximum observed effect is {emax:.1f}% inhibition, below the "
            f"{MIN_EMAX_FOR_IC50:.0f}% needed to support an IC50; AUC and Emax are "
            "still reported"
        )
        return build(FitStatus.NO_EFFECT)

    ordered = sorted(usable, key=lambda p: p.concentration_um)
    log_x = np.array([math.log10(p.concentration_um) for p in ordered], dtype=float)
    y = np.array([p.mean_viability for p in ordered], dtype=float)

    initial = [float(np.min(y)), float(np.max(y)), float(np.median(log_x)), 1.0]
    bounds = (
        [-50.0, 0.0, log_x.min() - 3.0, 0.1],
        [150.0, 200.0, log_x.max() + 3.0, 10.0],
    )
    try:
        params, _ = curve_fit(
            four_parameter_logistic, log_x, y, p0=initial, bounds=bounds, maxfev=20_000
        )
    except (RuntimeError, ValueError) as exc:
        notes.append(f"curve fit did not converge: {exc}")
        return build(FitStatus.FIT_FAILED)

    bottom, top, log_ic50, hill = (float(v) for v in params)
    r2 = _r_squared(y, four_parameter_logistic(log_x, *params))

    # A parameter resting on its constraint means the optimiser ran out of room
    # rather than finding a minimum: the fit is degenerate and the Hill slope in
    # particular is not interpretable. Report it rather than presenting the
    # boundary value as an estimate.
    for name, value, (low, high) in (
        ("Hill slope", hill, (bounds[0][3], bounds[1][3])),
        ("fitted top", top, (bounds[0][1], bounds[1][1])),
        ("fitted bottom", bottom, (bounds[0][0], bounds[1][0])),
    ):
        if math.isclose(value, low, rel_tol=1e-6) or math.isclose(value, high, rel_tol=1e-6):
            notes.append(
                f"{name} converged to its constraint ({value:.3g}); the fit is poorly "
                "determined and its shape parameters should not be interpreted"
            )

    # --- solve the fitted curve for 50% viability, rather than using log_ic50 ---
    # log_ic50 is the curve's inflection point, which equals the 50% viability
    # point only when top = 100 and bottom = 0. Controls rarely make that exact,
    # so the crossing is solved explicitly.
    ic50: float | None = None
    censored = False
    bound = ""
    low, high = min(top, bottom), max(top, bottom)
    if not (low < IC50_VIABILITY_LEVEL < high):
        censored = True
        bound = ">"
        ic50 = ordered[-1].concentration_um
        notes.append(
            f"fitted curve spans {low:.1f}-{high:.1f}% viability and never crosses "
            f"{IC50_VIABILITY_LEVEL:.0f}%; IC50 reported as a bound at the highest "
            "tested concentration"
        )
    else:
        # Solve top + (bottom - top)/(1 + D) = 50 for D, then x:
        #   D = (bottom - 50) / (50 - top)
        #   x = log_ic50 - log10(D) / hill
        ratio = (bottom - IC50_VIABILITY_LEVEL) / (IC50_VIABILITY_LEVEL - top)
        crossing_log = log_ic50 - math.log10(ratio) / hill if ratio > 0 else log_ic50
        crossing = 10.0**crossing_log
        if crossing > ordered[-1].concentration_um:
            censored, bound = True, ">"
            ic50 = ordered[-1].concentration_um
            notes.append(
                f"50% viability is reached only above the highest tested "
                f"concentration ({ordered[-1].concentration_um:.4g} uM)"
            )
        elif crossing < ordered[0].concentration_um:
            censored, bound = True, "<"
            ic50 = ordered[0].concentration_um
            notes.append(
                f"50% viability is already exceeded at the lowest tested "
                f"concentration ({ordered[0].concentration_um:.4g} uM)"
            )
        else:
            ic50 = crossing

    if r2 is not None and r2 < 0.8:
        notes.append(f"fit quality is poor (R squared {r2:.2f}); treat the IC50 with caution")

    return build(
        FitStatus.CENSORED if censored else FitStatus.FITTED,
        ic50=ic50,
        censored=censored,
        bound=bound,
        hill=hill,
        top=top,
        bottom=bottom,
        r2=r2,
    )


def collate_dose_points(wells) -> dict[tuple[str, str], tuple[list[DosePoint], set[str]]]:
    """Group usable treatment wells into dose points per model x compound.

    ``wells`` is any iterable of :class:`~pipeline.normalise.WellResult`.
    Replicates at the same concentration -- four per plate on these layouts,
    across two blocks -- are averaged into one point.
    """
    grouped: dict[tuple[str, str, float], list[float]] = defaultdict(list)
    plates: dict[tuple[str, str], set[str]] = defaultdict(set)

    for well in wells:
        if well.content_kind != "treatment" or not well.is_usable:
            continue
        if well.percent_viability is None or not well.concentration_um:
            continue
        key = (well.model_id, well.compound, round(well.concentration_um, 12))
        grouped[key].append(well.percent_viability)
        plates[(well.model_id, well.compound)].add(well.plate_barcode)

    series: dict[tuple[str, str], list[DosePoint]] = defaultdict(list)
    for (model_id, compound, concentration), values in grouped.items():
        series[(model_id, compound)].append(
            DosePoint(
                concentration_um=concentration,
                mean_viability=stats.fmean(values),
                sd_viability=stats.stdev(values) if len(values) > 1 else None,
                n_wells=len(values),
            )
        )
    return {key: (sorted(points, key=lambda p: p.concentration_um), plates[key])
            for key, points in series.items()}
