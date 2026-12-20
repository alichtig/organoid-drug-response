"""Canonical compound naming.

Compound names in the layout spreadsheet were typed by hand across two revisions
and two authors. The same drug appears under different spellings, different
capitalisation, with trailing whitespace, and -- in one case -- under two
entirely different names:

* ``Trametinb`` is a typo for trametinib (Layout A, row 11).
* ``Gemcitabine `` carries a trailing space (Layout A, row 15).
* ``osimertinib`` is lowercase while every other entry is capitalised.
* ``5-FU`` (Layout A) and ``5-Fluorouracil`` (Layout B) are the same compound.
  Left alone, results for it split into two unrelated dose-response entries.

Canonicalisation is deliberately a lookup table, not fuzzy matching. A silent
fuzzy match between two real but different drugs is a scientific error, not a
formatting one, so an unknown name raises and must be added here on purpose.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

#: Canonical name -> every spelling seen or plausibly expected for it.
#: Keys are the canonical display names used in all outputs.
COMPOUND_ALIASES: dict[str, tuple[str, ...]] = {
    "trametinib": ("trametinib", "trametinb", "tra"),
    "sotorasib": ("sotorasib", "sot", "amg510", "amg-510"),
    "gemcitabine": ("gemcitabine", "gem"),
    "oxaliplatin": ("oxaliplatin", "oxa"),
    "fluorouracil": ("fluorouracil", "5-fluorouracil", "5fluorouracil", "5-fu", "5fu"),
    "paclitaxel": ("paclitaxel", "ptx"),
    "olaparib": ("olaparib", "ola"),
    "osimertinib": ("osimertinib", "osi"),
    "cisplatin": ("cisplatin", "cis"),
    "sn-38": ("sn-38", "sn38"),
    "alpelisib": ("alpelisib", "alp"),
    "palbociclib": ("palbociclib", "pal"),
    "docetaxel": ("docetaxel", "doc"),
    "staurosporine": ("staurosporine", "sts", "stauro"),
}

#: Well contents that are controls rather than test compounds.
CONTROL_KINDS: dict[str, str] = {
    "dmso": "vehicle",
    "dmso(vehicle)": "vehicle",
    "vehicle": "vehicle",
    "staurosporine": "positive",
    "staurosporine(killcontrol)": "positive",
    "sts": "positive",
    "media": "media_only",
    "mediaonly": "media_only",
    "mediaonly(nocells)": "media_only",
    "empty": "empty",
}

_LOOKUP: dict[str, str] = {
    alias: canonical for canonical, aliases in COMPOUND_ALIASES.items() for alias in aliases
}


class UnknownCompoundError(KeyError):
    """Raised when a compound name is not in the alias table."""


def _fold(name: object) -> str:
    """Normalise a name for lookup: NFKD, lowercase, strip all whitespace."""
    text = unicodedata.normalize("NFKD", str(name)).strip().lower()
    return re.sub(r"\s+", "", text)


@dataclass(frozen=True)
class WellContent:
    """What a well contains, after canonicalisation."""

    canonical_name: str
    raw_name: str
    kind: str  # "treatment" | "vehicle" | "positive" | "media_only" | "empty"

    @property
    def is_treatment(self) -> bool:
        return self.kind == "treatment"

    @property
    def is_control(self) -> bool:
        return self.kind in {"vehicle", "positive"}


def canonicalise(name: object) -> WellContent:
    """Map a spreadsheet name to canonical form.

    Raises :class:`UnknownCompoundError` for anything not in the tables above,
    so a new or misspelled drug is a loud failure rather than a quiet one.
    """
    raw = str(name).strip()
    folded = _fold(raw)
    if not folded:
        raise UnknownCompoundError("compound name is empty")

    # Strip a parenthetical gloss, e.g. "Staurosporine (kill control)".
    base = _fold(re.sub(r"\(.*?\)", "", raw))

    for key in (folded, base):
        if key in CONTROL_KINDS:
            kind = CONTROL_KINDS[key]
            canonical = {
                "positive": "staurosporine",
                "vehicle": "dmso",
                "media_only": "media",
                "empty": "empty",
            }[kind]
            return WellContent(canonical_name=canonical, raw_name=raw, kind=kind)

    for key in (folded, base):
        if key in _LOOKUP:
            return WellContent(canonical_name=_LOOKUP[key], raw_name=raw, kind="treatment")

    raise UnknownCompoundError(
        f"unknown compound {raw!r}; add it to COMPOUND_ALIASES in pipeline/compounds.py"
    )
