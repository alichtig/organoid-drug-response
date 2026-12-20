"""Altair figures for the app.

Colour follows the job the data does, per the data-visualisation method:

* The **plate heatmap** encodes a continuous magnitude (percent viability), so
  it uses a single-hue sequential blue ramp, light to dark. Lightest means
  "near zero viability", which lets dead wells recede toward the surface and
  live wells read as solid. A rainbow scale would imply category boundaries that
  do not exist in a continuous measure.
* **Dose-response** plots one series (one model x compound), so it carries no
  legend. Points and the fitted line share the series colour and are told apart
  by mark shape, not hue.
* **QC status** uses the reserved status palette, and is always paired with a
  glyph and a word -- never colour alone.

Excluded and unmeasured wells are deliberately *not* given a step of the
sequential ramp. They have no value, and painting them at one end of a magnitude
scale would make "missing" look like "dead". They are drawn in neutral grey with
an overlaid glyph.
"""

from __future__ import annotations

import math

import altair as alt
import numpy as np
import pandas as pd

# --- palette (validated reference instance) ------------------------------
SURFACE = "#ffffff"
INK_PRIMARY = "#191919"
INK_SECONDARY = "#666666"
GRIDLINE = "#e7e7e7"

SERIES_1 = "#257de0"          # categorical slot 1, blue
SERIES_2 = "#f47230"          # categorical slot 2, orange

#: Single-hue sequential ramp, step 100 -> 700.
SEQUENTIAL_BLUE = [
    "#cce3fd", "#b6d5f8", "#9dc8f7", "#84b9f3", "#6aabf1", "#519ced",
    "#338ced", "#257de0", "#2370cd", "#1b64be", "#1757ac", "#0f4a96", "#0e3d7e",
]

STATUS = {"good": "#0aac23", "warning": "#fbb315", "serious": "#f18a59", "critical": "#dc3c3d"}

MISSING_FILL = "#e7e7e7"
MISSING_INK = "#666666"

PLATE_ROWS = list("ABCDEFGHIJKLMNOP")
PLATE_COLUMNS = list(range(1, 25))


def _base_config(chart: alt.Chart) -> alt.Chart:
    """Recessive chrome: hairline grid, secondary ink on axes, no chart border."""
    return (
        chart.configure_view(stroke=None)
        .configure_axis(
            grid=True,
            gridColor=GRIDLINE,
            gridWidth=1,
            domainColor=GRIDLINE,
            tickColor=GRIDLINE,
            labelColor=INK_SECONDARY,
            titleColor=INK_SECONDARY,
            labelFontSize=11,
            titleFontSize=12,
            titleFontWeight="normal",
        )
        .configure_legend(
            labelColor=INK_SECONDARY, titleColor=INK_SECONDARY,
            labelFontSize=11, titleFontSize=11, titleFontWeight="normal",
        )
        .configure_title(color=INK_PRIMARY, fontSize=14, fontWeight=600, anchor="start")
    )


def plate_heatmap(
    wells: pd.DataFrame,
    *,
    value_column: str = "percent_viability",
    title: str = "",
) -> alt.LayerChart:
    """16 x 24 heatmap of one plate read.

    ``value_column`` is ``percent_viability`` or ``raw_value``. Wells with no
    value -- excluded, or never measured by the reader -- are drawn grey with a
    glyph rather than given a colour from the magnitude ramp.
    """
    frame = wells.copy()
    frame["row_letter"] = pd.Categorical(frame["row_letter"], categories=PLATE_ROWS, ordered=True)
    frame["value"] = pd.to_numeric(frame[value_column], errors="coerce")
    frame["has_value"] = frame["value"].notna()
    frame["why_missing"] = frame.apply(
        lambda r: (r["exclusion_reason"] or "no measurement")
        if not r["has_value"] else "",
        axis=1,
    )
    frame["label"] = frame["compound"].fillna("") + frame["concentration_um"].apply(
        lambda c: "" if pd.isna(c) else f"  {c:.4g} uM"
    )

    shared_x = alt.X(
        "column_number:O",
        title="Column",
        axis=alt.Axis(labelAngle=0, values=[1, 4, 8, 12, 16, 20, 24]),
        scale=alt.Scale(domain=PLATE_COLUMNS),
    )
    shared_y = alt.Y("row_letter:O", title="Row", scale=alt.Scale(domain=PLATE_ROWS))
    tooltip = [
        alt.Tooltip("well_id:N", title="Well"),
        alt.Tooltip("content_kind:N", title="Content"),
        alt.Tooltip("label:N", title="Compound"),
        alt.Tooltip("raw_value:Q", title="Raw RLU", format=",.0f"),
        alt.Tooltip("percent_viability:Q", title="Viability %", format=".1f"),
        alt.Tooltip("why_missing:N", title="Note"),
    ]

    measured = (
        alt.Chart(frame[frame["has_value"]])
        .mark_rect(stroke=SURFACE, strokeWidth=1)   # 1px surface gap between cells
        .encode(
            x=shared_x,
            y=shared_y,
            color=alt.Color(
                "value:Q",
                title=("Viability %" if value_column == "percent_viability" else "RLU"),
                # Percent viability is pinned to 0-100 and clamped rather than
                # fitted to each plate's own range. An auto domain would give
                # every plate its own scale, so the same colour would mean a
                # different viability on each one and two plates could not be
                # compared by eye -- which is most of the point of a heatmap in a
                # review tool. Values outside the range (control scatter above
                # 100%) clamp to the end steps; they are still exact in the
                # tooltip and the well table.
                scale=(
                    alt.Scale(range=SEQUENTIAL_BLUE, domain=[0, 100], clamp=True)
                    if value_column == "percent_viability"
                    else alt.Scale(range=SEQUENTIAL_BLUE)
                ),
                legend=alt.Legend(gradientLength=160, format=".0f"),
            ),
            tooltip=tooltip,
        )
    )
    missing = (
        alt.Chart(frame[~frame["has_value"]])
        .mark_rect(fill=MISSING_FILL, stroke=SURFACE, strokeWidth=1)
        .encode(x=shared_x, y=shared_y, tooltip=tooltip)
    )
    glyph = (
        alt.Chart(frame[~frame["has_value"]])
        .mark_text(text="\u00d7", color=MISSING_INK, fontSize=13, fontWeight="bold")
        .encode(x=shared_x, y=shared_y, tooltip=tooltip)
    )

    layered = alt.layer(missing, measured, glyph).properties(
        width=620, height=380, title=title
    )
    return _base_config(layered)


def dose_response_chart(
    points: pd.DataFrame,
    fit: dict | None,
    *,
    title: str = "",
) -> alt.LayerChart:
    """Observed points with the fitted curve, on a log concentration axis.

    One series, so no legend: the fitted line and the observed points are
    distinguished by mark, and the curve is labelled in the title. Error bars
    show the replicate standard deviation where there is more than one well.
    """
    frame = points.copy()
    frame["sd_viability"] = frame["sd_viability"].fillna(0.0)
    frame["lower"] = frame["mean_viability"] - frame["sd_viability"]
    frame["upper"] = frame["mean_viability"] + frame["sd_viability"]

    x_axis = alt.X(
        "concentration_um:Q",
        title="Concentration (\u00b5M, log scale)",
        scale=alt.Scale(type="log", nice=False, padding=18),
        axis=alt.Axis(format=".4g", tickCount=6, labelAngle=0),
    )
    y_axis = alt.Y(
        "mean_viability:Q",
        title="Viability (%)",
        scale=alt.Scale(domain=[-10, 120], nice=False),
    )

    layers: list[alt.Chart] = []

    # Reference line at 50% viability: the level IC50 is defined against.
    layers.append(
        alt.Chart(pd.DataFrame({"y": [50]}))
        .mark_rule(color=GRIDLINE, strokeWidth=1, strokeDash=[4, 3])
        .encode(y=alt.Y("y:Q", scale=alt.Scale(domain=[-10, 120], nice=False)))
    )

    if fit is not None and fit.get("hill_slope") and fit.get("fit_top") is not None:
        curve = _fitted_curve(fit, frame["concentration_um"])
        if curve is not None:
            layers.append(
                alt.Chart(curve)
                .mark_line(color=SERIES_1, strokeWidth=2)     # 2px line
                .encode(x=x_axis, y=alt.Y("fitted:Q", scale=alt.Scale(domain=[-10, 120], nice=False)))
            )

    layers.append(
        alt.Chart(frame)
        .mark_rule(color=SERIES_1, strokeWidth=1, opacity=0.5)
        .encode(x=x_axis, y=alt.Y("lower:Q", title=""), y2="upper:Q")
    )
    layers.append(
        alt.Chart(frame)
        .mark_point(
            color=SERIES_1, fill=SERIES_1, size=70, stroke=SURFACE, strokeWidth=2,
        )   # >=8px marker with a 2px surface ring
        .encode(
            x=x_axis,
            y=y_axis,
            tooltip=[
                alt.Tooltip("concentration_um:Q", title="Concentration (\u00b5M)", format=".4g"),
                alt.Tooltip("mean_viability:Q", title="Mean viability %", format=".1f"),
                alt.Tooltip("sd_viability:Q", title="SD", format=".1f"),
                alt.Tooltip("n_wells:Q", title="Wells"),
            ],
        )
    )

    layered = alt.layer(*layers).properties(width=560, height=340, title=title)
    return _base_config(layered)


def _fitted_curve(fit: dict, concentrations: pd.Series) -> pd.DataFrame | None:
    """Evaluate the stored 4PL parameters over the tested range, for drawing.

    Deliberately drawn only across the concentrations actually tested. Extending
    the line past the data would show a confident curve where no measurement
    exists, which is the visual form of the extrapolated IC50 the pipeline
    refuses to report (DECISIONS.md D23).
    """
    try:
        top = float(fit["fit_top"])
        bottom = float(fit["fit_bottom"])
        hill = float(fit["hill_slope"])
        ic50 = fit.get("ic50_um")
        if ic50 is None or not concentrations.size:
            return None
        log_ic50 = math.log10(float(ic50))
    except (TypeError, ValueError, KeyError):
        return None

    low, high = float(concentrations.min()), float(concentrations.max())
    if low <= 0 or high <= low:
        return None
    grid = np.logspace(math.log10(low), math.log10(high), 120)
    fitted = top + (bottom - top) / (1.0 + 10.0 ** ((log_ic50 - np.log10(grid)) * hill))
    return pd.DataFrame({"concentration_um": grid, "fitted": fitted})


def qc_status_glyph(status: str) -> str:
    """Status as glyph plus word, so colour never carries the meaning alone."""
    return "\u2713 pass" if str(status).lower() == "pass" else "\u2717 fail"
