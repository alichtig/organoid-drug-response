"""Canonical identifiers and date resolution for hand-entered records.

``run_sheet.csv`` was filled in at the bench and every row but the first
deviates from the documented format. Identifiers are reformatted here; the
caller is expected to record a :class:`~pipeline.corrections.Correction` for
each change.

Dates are the subtle part. The run sheet mixes three conventions:

* ``2026-11-02``  ISO, unambiguous
* ``11/2/2026``   month first (row MC384-10234)
* ``02/11/2026``  day first  (row MC384-10235)

Every slash-formatted date in this packet has both components <= 12, so none can
be resolved from its own text. Rather than assume a locale, we anchor on the
plate reader: the instrument writes its own read timestamp, and that is a
machine record rather than a hand entry. Whichever reading of the run sheet's
read date matches the reader fixes the convention for that row, and the seeded
and treated dates are then parsed the same way. Rows with no reader record fall
back to the ordering constraint seeded <= treated <= read.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

#: Tissue codes from the data guide, used to validate model IDs.
TISSUE_CODES: dict[str, str] = {
    "LU": "lung",
    "CR": "colorectal",
    "PA": "pancreas",
    "BR": "breast",
    "OV": "ovary",
}

_DASHES = "-\u2010\u2011\u2012\u2013\u2014\u2212"


class IdentifierError(ValueError):
    """Raised when an identifier cannot be mapped to canonical form."""


class DateError(ValueError):
    """Raised when a date string cannot be interpreted."""


def _strip(raw: object) -> str:
    return "" if raw is None else str(raw).strip()


def _separators_to_dash(text: str) -> str:
    """Normalise underscores, spaces and dash variants to a single hyphen."""
    text = re.sub(f"[{re.escape(_DASHES)}]", "-", text)
    return re.sub(r"[\s_]+", "-", text)


def canonical_plate_barcode(raw: object) -> str:
    """Return ``MC384-NNNNN``.

    Handles the five spellings in the run sheet: ``MC384-10233``,
    ``mc384-10234``, ``MC384 10235``, ``MC38410236`` and ``MC384-10237 ``.
    """
    text = _separators_to_dash(_strip(raw).upper())
    text = text.replace("-", "")
    match = re.fullmatch(r"MC384(\d{5})", text)
    if not match:
        raise IdentifierError(f"cannot parse plate barcode: {raw!r}")
    return f"MC384-{match.group(1)}"


def canonical_model_id(raw: object) -> str:
    """Return ``ORG-<TISSUE>-NNN``.

    Handles ``org_lu_22`` (underscores, unpadded number), ``ORG-CR-31``
    (unpadded) and ``ORGPA007`` (no separators). The numeric part is zero-padded
    to three digits, so ``ORG-LU-22`` and ``ORG-LU-022`` are the same model
    rather than two.
    """
    text = _separators_to_dash(_strip(raw).upper()).replace("-", "")
    match = re.fullmatch(r"ORG([A-Z]{2})(\d{1,3})", text)
    if not match:
        raise IdentifierError(f"cannot parse model ID: {raw!r}")
    tissue, number = match.group(1), match.group(2)
    if tissue not in TISSUE_CODES:
        raise IdentifierError(
            f"unknown tissue code {tissue!r} in model ID {raw!r}; "
            f"known codes are {sorted(TISSUE_CODES)}"
        )
    return f"ORG-{tissue}-{int(number):03d}"


def canonical_operator(raw: object) -> str:
    """Operator initials, uppercased and stripped of punctuation."""
    text = re.sub(r"[^A-Za-z]", "", _strip(raw)).upper()
    if not text:
        raise IdentifierError(f"cannot parse operator: {raw!r}")
    return text


#: Reader-export ``Operator:`` values map to run-sheet initials.
_OPERATOR_LOGINS: dict[str, str] = {
    "JKIM": "JK",
    "RSINGH": "RS",
    "EHALL": "EH",
}


def operator_from_login(raw: object) -> str | None:
    """Map an instrument login such as ``jkim`` to bench initials (``JK``)."""
    return _OPERATOR_LOGINS.get(_strip(raw).upper())


@dataclass(frozen=True)
class DateCandidates:
    """Possible readings of one date string."""

    raw: str
    iso: date | None = None
    day_first: date | None = None
    month_first: date | None = None

    @property
    def is_ambiguous(self) -> bool:
        """True when day-first and month-first give different valid dates."""
        return (
            self.iso is None
            and self.day_first is not None
            and self.month_first is not None
            and self.day_first != self.month_first
        )

    @property
    def unambiguous(self) -> date | None:
        """The single possible reading, if there is only one."""
        if self.iso is not None:
            return self.iso
        options = {d for d in (self.day_first, self.month_first) if d is not None}
        return options.pop() if len(options) == 1 else None


def date_candidates(raw: object) -> DateCandidates:
    """Enumerate the readings of a date string without choosing between them."""
    text = _strip(raw)
    if not text:
        raise DateError("date is empty")

    iso = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", text)
    if iso:
        year, month, day = (int(g) for g in iso.groups())
        try:
            return DateCandidates(raw=text, iso=date(year, month, day))
        except ValueError as exc:
            raise DateError(f"impossible ISO date: {text!r}") from exc

    slash = re.fullmatch(r"(\d{1,2})[/.](\d{1,2})[/.](\d{4})", text)
    if not slash:
        raise DateError(f"unrecognised date format: {text!r}")
    first, second, year = (int(g) for g in slash.groups())

    def _maybe(day: int, month: int) -> date | None:
        try:
            return date(year, month, day)
        except ValueError:
            return None

    return DateCandidates(
        raw=text,
        day_first=_maybe(first, second),
        month_first=_maybe(second, first),
    )


def resolve_date(raw: object, *, day_first: bool | None = None) -> date:
    """Resolve a date string, using ``day_first`` only when needed.

    Raises if the string is ambiguous and no convention was supplied, rather
    than silently defaulting to one locale's reading.
    """
    candidates = date_candidates(raw)
    settled = candidates.unambiguous
    if settled is not None:
        return settled
    if day_first is None:
        raise DateError(
            f"ambiguous date {candidates.raw!r}: could be "
            f"{candidates.day_first} (day first) or {candidates.month_first} "
            "(month first), and no convention was supplied"
        )
    chosen = candidates.day_first if day_first else candidates.month_first
    if chosen is None:
        raise DateError(f"date {candidates.raw!r} is invalid read {'day' if day_first else 'month'} first")
    return chosen


def infer_day_first(ambiguous_raw: object, known: date) -> bool | None:
    """Work out a row's date convention by matching against a known date.

    ``known`` is the plate reader's own read date, which is a machine record and
    therefore trusted over the hand-written run sheet. Returns ``None`` when
    neither reading matches, which means the two records genuinely disagree and
    the caller must flag it rather than pick one.
    """
    candidates = date_candidates(ambiguous_raw)
    if candidates.iso is not None:
        return None
    if candidates.day_first == known and candidates.month_first != known:
        return True
    if candidates.month_first == known and candidates.day_first != known:
        return False
    return None
