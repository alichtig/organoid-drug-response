"""Concentration parsing and unit normalisation.

The plate-layout spreadsheet was maintained by hand and its unit strings are
inconsistent: ``uM``, ``µM`` and ``μM`` all appear for micromolar. The last two
look identical on screen but are different codepoints -- U+00B5 MICRO SIGN and
U+03BC GREEK SMALL LETTER MU. Comparing them as plain strings silently splits
one compound's dose series into two.

We normalise with Unicode NFKD, which decomposes U+00B5 to U+03BC, so both
spellings collapse to the same key before lookup.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

#: Molar units, as multipliers to micromolar (our canonical reporting unit).
_MOLAR_TO_UM: dict[str, float] = {
    "m": 1_000_000.0,
    "mm": 1_000.0,
    "um": 1.0,
    "nm": 0.001,
    "pm": 0.000001,
}

#: Non-molar units we recognise but never convert to molar.
_NON_MOLAR: frozenset[str] = frozenset({"%v/v", "%w/v", "%"})

CANONICAL_MOLAR_UNIT = "uM"


class UnitError(ValueError):
    """Raised when a unit string cannot be interpreted."""


def normalise_unit(raw: str) -> str:
    """Return a canonical lookup key for a unit string.

    Collapses Unicode mu variants, strips whitespace, lowercases, and removes
    internal spaces so ``"% v/v"`` and ``"%v/v"`` agree.

    >>> normalise_unit("\u00b5M") == normalise_unit("\u03bcM") == "um"
    True
    """
    text = unicodedata.normalize("NFKD", str(raw)).strip().lower()
    text = text.replace("\u03bc", "u")  # mu -> u after NFKD folds U+00B5 to U+03BC
    text = re.sub(r"\s+", "", text)
    return text


@dataclass(frozen=True)
class Concentration:
    """A concentration with its unit, plus the text it was read from.

    ``raw_text`` is retained so a scientist can always see what the spreadsheet
    actually said, even after conversion.
    """

    value: float
    unit: str
    raw_text: str = ""

    @property
    def is_molar(self) -> bool:
        return normalise_unit(self.unit) in _MOLAR_TO_UM

    def to_um(self) -> float | None:
        """Convert to micromolar, or ``None`` for non-molar units.

        Returning ``None`` rather than raising lets vehicle controls (``0.1 %
        v/v`` DMSO) live in the same table as dosed wells without inventing a
        molar value for them.
        """
        key = normalise_unit(self.unit)
        if key in _MOLAR_TO_UM:
            return self.value * _MOLAR_TO_UM[key]
        if key in _NON_MOLAR:
            return None
        raise UnitError(f"unrecognised unit: {self.unit!r}")

    def __str__(self) -> str:
        return f"{self.value:g} {self.unit}"


def parse_concentration(value: object, unit: object) -> Concentration:
    """Build a :class:`Concentration` from spreadsheet cells.

    Accepts the number and unit in separate cells (how the layout sheets store
    them). Rejects an unknown unit loudly rather than defaulting to micromolar,
    because a wrong default here shifts every IC50 on the plate by 1000x.
    """
    if value is None or str(value).strip() == "":
        raise UnitError("concentration value is empty")
    try:
        numeric = float(str(value).strip())
    except ValueError as exc:
        raise UnitError(f"concentration value is not numeric: {value!r}") from exc

    unit_text = str(unit).strip() if unit is not None else ""
    key = normalise_unit(unit_text)
    if key not in _MOLAR_TO_UM and key not in _NON_MOLAR:
        raise UnitError(f"unrecognised unit: {unit_text!r}")
    return Concentration(value=numeric, unit=unit_text, raw_text=f"{value} {unit_text}".strip())


def dilution_series(
    top_um: float,
    *,
    points: int,
    fold: float,
    ascending: bool,
) -> list[float]:
    """Generate a serial dilution series in micromolar.

    ``top_um`` is always the *highest* concentration in the series. ``ascending``
    controls the order of the returned list, i.e. how the series is laid out
    across plate columns -- not which end is strongest.

    Layout A states the highest concentration sits in the first column of each
    block; Layout B states the lowest does. Getting this backwards inverts every
    dose-response curve while still producing a plausible-looking fit, so the
    direction is an explicit argument with no default.
    """
    if points < 1:
        raise ValueError("points must be >= 1")
    if fold <= 1:
        raise ValueError("fold dilution must be > 1")
    descending = [top_um / (fold**step) for step in range(points)]
    return list(reversed(descending)) if ascending else descending
