"""Input validation for the app's data-entry forms.

Bad input is rejected with a message a bench scientist can act on, never stored
silently. Each rule exists because the packet contains an example of the problem
it catches, so the messages name the real case where that helps.

Validation returns a list of problems rather than raising on the first one: a
technician filling in seven fields should see everything wrong at once, not
discover it one submit at a time.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum

from pipeline.identifiers import (
    IdentifierError,
    canonical_model_id,
    canonical_plate_barcode,
    canonical_operator,
)
from pipeline.layouts import LayoutError, canonical_layout_id

#: A plate seeded more than this long before treatment is almost certainly a
#: typo rather than a real experiment.
MAX_SEED_TO_TREAT_DAYS = 30

#: Likewise for treatment to read: CTG assays run days, not months.
MAX_TREAT_TO_READ_DAYS = 30


class Severity(StrEnum):
    ERROR = "error"      # blocks submission
    WARNING = "warning"  # allowed, but surfaced


@dataclass(frozen=True)
class Problem:
    field: str
    severity: Severity
    message: str

    @property
    def blocking(self) -> bool:
        return self.severity is Severity.ERROR


@dataclass(frozen=True)
class ValidatedRun:
    """A plate run with canonical identifiers, if validation passed."""

    plate_barcode: str
    model_id: str
    layout_id: str
    seeded_date: date | None
    treated_date: date | None
    read_date: date | None
    operator: str
    notes: str


def validate_plate_run(
    *,
    plate_barcode: str,
    model_id: str,
    layout_id: str,
    seeded_date: date | None,
    treated_date: date | None,
    read_date: date | None,
    operator: str,
    notes: str,
    known_models: set[str],
    known_layouts: set[str],
    existing_barcodes: set[str],
    today: date | None = None,
) -> tuple[ValidatedRun | None, list[Problem]]:
    """Validate a plate-run registration.

    Returns the canonical run and an empty problem list when valid, or
    ``(None, problems)`` when any problem is blocking.
    """
    today = today or date.today()
    problems: list[Problem] = []

    # --- plate barcode -------------------------------------------------
    canonical_barcode = ""
    try:
        canonical_barcode = canonical_plate_barcode(plate_barcode)
    except IdentifierError:
        problems.append(
            Problem(
                "plate_barcode",
                Severity.ERROR,
                f"{plate_barcode!r} is not a plate barcode. Expected MC384 followed by "
                "five digits, for example MC384-10233.",
            )
        )
    else:
        if canonical_barcode in existing_barcodes:
            problems.append(
                Problem(
                    "plate_barcode",
                    Severity.ERROR,
                    f"{canonical_barcode} is already registered. Barcodes identify a "
                    "physical plate, so two runs cannot share one.",
                )
            )
        elif canonical_barcode != plate_barcode.strip():
            problems.append(
                Problem(
                    "plate_barcode",
                    Severity.WARNING,
                    f"Reformatted {plate_barcode.strip()!r} to {canonical_barcode}.",
                )
            )

    # --- model ---------------------------------------------------------
    canonical_model = ""
    try:
        canonical_model = canonical_model_id(model_id)
    except IdentifierError as exc:
        problems.append(Problem("model_id", Severity.ERROR, str(exc)))
    else:
        if canonical_model not in known_models:
            close = sorted(
                m for m in known_models
                if m[:6] == canonical_model[:6] or m[-3:] == canonical_model[-3:]
            )[:3]
            hint = f" Did you mean {', '.join(close)}?" if close else ""
            problems.append(
                Problem(
                    "model_id",
                    Severity.ERROR,
                    f"{canonical_model} is not in the model registry.{hint}",
                )
            )
        elif canonical_model != model_id.strip():
            problems.append(
                Problem(
                    "model_id",
                    Severity.WARNING,
                    f"Reformatted {model_id.strip()!r} to {canonical_model}.",
                )
            )

    # --- layout --------------------------------------------------------
    canonical_layout = ""
    try:
        canonical_layout = canonical_layout_id(layout_id)
    except LayoutError:
        problems.append(
            Problem(
                "layout_id",
                Severity.ERROR,
                f"{layout_id!r} is not a layout. Expected a single letter, "
                "for example A or LAYOUT-A.",
            )
        )
    else:
        if canonical_layout not in known_layouts:
            problems.append(
                Problem(
                    "layout_id",
                    Severity.ERROR,
                    f"{canonical_layout} is not defined in plate_layouts.xlsx. "
                    f"Known layouts: {', '.join(sorted(known_layouts))}.",
                )
            )

    # --- operator ------------------------------------------------------
    canonical_op = ""
    try:
        canonical_op = canonical_operator(operator)
    except IdentifierError:
        problems.append(
            Problem("operator", Severity.ERROR, "Operator initials are required.")
        )

    # --- dates ---------------------------------------------------------
    problems.extend(
        _validate_dates(
            seeded_date=seeded_date,
            treated_date=treated_date,
            read_date=read_date,
            today=today,
        )
    )

    if any(p.blocking for p in problems):
        return None, problems

    return (
        ValidatedRun(
            plate_barcode=canonical_barcode,
            model_id=canonical_model,
            layout_id=canonical_layout,
            seeded_date=seeded_date,
            treated_date=treated_date,
            read_date=read_date,
            operator=canonical_op,
            notes=notes.strip(),
        ),
        problems,
    )


def _validate_dates(
    *,
    seeded_date: date | None,
    treated_date: date | None,
    read_date: date | None,
    today: date,
) -> list[Problem]:
    problems: list[Problem] = []

    if seeded_date is None:
        problems.append(
            Problem("seeded_date", Severity.ERROR, "A seeding date is required.")
        )

    for field, value in (
        ("seeded_date", seeded_date),
        ("treated_date", treated_date),
        ("read_date", read_date),
    ):
        if value and value > today:
            problems.append(
                Problem(
                    field,
                    Severity.ERROR,
                    f"{value.isoformat()} is in the future.",
                )
            )

    # Ordering: a plate cannot be treated before it is seeded, or read before
    # it is treated.
    if seeded_date and treated_date and treated_date < seeded_date:
        problems.append(
            Problem(
                "treated_date",
                Severity.ERROR,
                f"Treated {treated_date.isoformat()} is before seeded "
                f"{seeded_date.isoformat()}.",
            )
        )
    if treated_date and read_date and read_date < treated_date:
        problems.append(
            Problem(
                "read_date",
                Severity.ERROR,
                f"Read {read_date.isoformat()} is before treated "
                f"{treated_date.isoformat()}.",
            )
        )
    if seeded_date and read_date and read_date < seeded_date:
        problems.append(
            Problem(
                "read_date",
                Severity.ERROR,
                f"Read {read_date.isoformat()} is before seeded "
                f"{seeded_date.isoformat()}.",
            )
        )

    # Implausible gaps are warnings, not errors: a long gap is unusual but a
    # technician may have a reason, and refusing it would make the app lie about
    # what happened at the bench.
    if seeded_date and treated_date:
        gap = (treated_date - seeded_date).days
        if gap > MAX_SEED_TO_TREAT_DAYS:
            problems.append(
                Problem(
                    "treated_date",
                    Severity.WARNING,
                    f"{gap} days between seeding and treatment is unusually long. "
                    "Check the dates are not transposed.",
                )
            )
    if treated_date and read_date:
        gap = (read_date - treated_date).days
        if gap > MAX_TREAT_TO_READ_DAYS:
            problems.append(
                Problem(
                    "read_date",
                    Severity.WARNING,
                    f"{gap} days between treatment and read is unusually long for a "
                    "CTG assay.",
                )
            )

    return problems


def validate_exclusion(
    *, well_id: str, reason: str, already_excluded: set[str]
) -> list[Problem]:
    """Validate a well exclusion. A reason is mandatory."""
    import re

    problems: list[Problem] = []
    well = well_id.strip().upper()

    if not re.fullmatch(r"[A-P](?:[1-9]|1[0-9]|2[0-4])", well):
        problems.append(
            Problem(
                "well_id",
                Severity.ERROR,
                f"{well_id!r} is not a 384-well label. Expected a row letter A-P "
                "and a column 1-24, for example F17.",
            )
        )
    elif well in already_excluded:
        problems.append(
            Problem("well_id", Severity.WARNING, f"{well} is already excluded.")
        )

    if not reason or not reason.strip():
        problems.append(
            Problem(
                "reason",
                Severity.ERROR,
                "A reason is required. It is stored with the exclusion so anyone "
                "reading the results later can see why this well was removed.",
            )
        )
    elif len(reason.strip()) < 5:
        problems.append(
            Problem(
                "reason",
                Severity.ERROR,
                "Give a little more detail - this reason is what a scientist reads "
                "when they ask why a well is missing.",
            )
        )

    return problems
