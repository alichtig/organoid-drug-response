"""Audit trail for every change the pipeline makes to the data.

The brief is explicit that silent fixes count against you even when the result
is correct. So every time the pipeline canonicalises an identifier, converts a
unit, infers a value, excludes a well, or chooses between conflicting records,
it emits a :class:`Correction`. These are written to the structured log *and*
persisted to a database table, so a scientist can answer "what did this thing
change, and on what evidence?" without reading the code.

``confidence`` is deliberately part of the record. Expanding ``ORGPA007`` to
``ORG-PA-007`` is mechanical and certain; inferring that ``ORG-OV-091`` means
``ORG-OV-019`` rests on a technician's note and is only probable. Collapsing
those two into an undifferentiated "fixed" would hide the distinction that
matters most to whoever reviews the run.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import StrEnum


class Action(StrEnum):
    """What the pipeline did to the value."""

    CANONICALISED = "canonicalised"  # reformatted, meaning unchanged
    CONVERTED = "converted"          # unit conversion
    INFERRED = "inferred"            # value supplied from other evidence
    EXCLUDED = "excluded"            # well or record removed from analysis
    SUPERSEDED = "superseded"        # one of several conflicting records chosen
    FLAGGED = "flagged"              # left as-is, but marked for attention
    DROPPED = "dropped"              # record removed entirely


class Confidence(StrEnum):
    """How much the correction rests on judgement rather than mechanics."""

    CERTAIN = "certain"      # deterministic reformat, no interpretation
    PROBABLE = "probable"    # supported by documented evidence
    UNCERTAIN = "uncertain"  # best available guess; needs human review


@dataclass(frozen=True)
class Correction:
    """One recorded change, with its evidence."""

    entity: str                 # table or file the record belongs to
    record_id: str              # plate barcode, well ID, row reference
    field: str                  # which field changed
    original_value: str
    corrected_value: str | None
    action: Action
    reason: str                 # why, in a scientist's words
    evidence: str               # where the justification came from
    confidence: Confidence
    detected_at: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc), compare=False
    )

    def as_row(self) -> dict[str, object]:
        """Flatten for database insertion."""
        row = asdict(self)
        row["action"] = str(self.action)
        row["confidence"] = str(self.confidence)
        return row

    def as_log_fields(self) -> dict[str, object]:
        """Key/value pairs for the structured log."""
        return {
            "event": "correction",
            "entity": self.entity,
            "record": self.record_id,
            "field": self.field,
            "action": str(self.action),
            "confidence": str(self.confidence),
            "from": self.original_value,
            "to": self.corrected_value,
            "evidence": self.evidence,
        }

    def __str__(self) -> str:
        arrow = f"{self.original_value!r} -> {self.corrected_value!r}"
        return f"[{self.action}/{self.confidence}] {self.entity}.{self.field} {self.record_id}: {arrow} ({self.reason})"


class CorrectionLog:
    """Collects corrections during a pipeline run.

    Deliberately append-only: nothing in the pipeline may retract a correction,
    because the record of what was changed is itself a result.
    """

    def __init__(self) -> None:
        self._entries: list[Correction] = []

    def record(
        self,
        *,
        entity: str,
        record_id: str,
        field: str,
        original_value: object,
        corrected_value: object,
        action: Action,
        reason: str,
        evidence: str,
        confidence: Confidence,
    ) -> Correction:
        correction = Correction(
            entity=entity,
            record_id=str(record_id),
            field=field,
            original_value="" if original_value is None else str(original_value),
            corrected_value=None if corrected_value is None else str(corrected_value),
            action=action,
            reason=reason,
            evidence=evidence,
            confidence=confidence,
        )
        self._entries.append(correction)
        return correction

    def __len__(self) -> int:
        return len(self._entries)

    def __iter__(self):
        return iter(self._entries)

    @property
    def entries(self) -> list[Correction]:
        return list(self._entries)

    def for_record(self, record_id: str) -> list[Correction]:
        return [c for c in self._entries if c.record_id == str(record_id)]

    def by_action(self, action: Action) -> list[Correction]:
        return [c for c in self._entries if c.action == action]

    def needs_review(self) -> list[Correction]:
        """Corrections a human should look at before trusting the results."""
        return [c for c in self._entries if c.confidence != Confidence.CERTAIN]

    def as_rows(self) -> list[dict[str, object]]:
        return [c.as_row() for c in self._entries]

    def summary(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for correction in self._entries:
            counts[str(correction.action)] = counts.get(str(correction.action), 0) + 1
        return counts
