"""Persistent store for data a technician enters in the app.

Why this is a separate database
-------------------------------
The pipeline rebuilds ``outputs/organoid.duckdb`` from scratch on every run
(DECISIONS.md A10), because "re-runnable from raw files with a single command"
has to mean the database is a pure function of the inputs. Anything a technician
types into the app would therefore be destroyed by the next pipeline run if it
were written there.

So manual entries live in their own file, ``outputs/app_data.duckdb``, which the
pipeline never truncates. The app reads both: generated results from the
pipeline database, manual entries and exclusions from this one, overlaid at
query time so a figure updates the moment a well is excluded. A future pipeline
run can also read this store as an additional input, which is what makes an
exclusion durable rather than a display-time overlay only.

Every write goes through :meth:`Store.record_audit`, so no table in here can be
changed without an audit row naming who, what, when and why.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path

import duckdb

DEFAULT_STORE_PATH = Path("outputs/app_data.duckdb")

SCHEMA = """
CREATE TABLE IF NOT EXISTS plate_run_entries (
    entry_id        VARCHAR PRIMARY KEY,
    plate_barcode   VARCHAR NOT NULL,
    model_id        VARCHAR NOT NULL,
    layout_id       VARCHAR NOT NULL,
    seeded_date     DATE,
    treated_date    DATE,
    read_date       DATE,
    operator        VARCHAR NOT NULL,
    notes           VARCHAR,
    entered_by      VARCHAR NOT NULL,
    entered_at      TIMESTAMP NOT NULL
);

CREATE TABLE IF NOT EXISTS well_exclusions (
    exclusion_id    VARCHAR PRIMARY KEY,
    plate_barcode   VARCHAR NOT NULL,
    read_time       TIMESTAMP,          -- NULL means every read of this plate
    well_id         VARCHAR NOT NULL,
    reason          VARCHAR NOT NULL,   -- required; enforced by validation
    excluded_by     VARCHAR NOT NULL,
    excluded_at     TIMESTAMP NOT NULL,
    withdrawn       BOOLEAN NOT NULL DEFAULT FALSE,
    withdrawn_by    VARCHAR,
    withdrawn_at    TIMESTAMP,
    withdrawn_reason VARCHAR
);

CREATE TABLE IF NOT EXISTS audit_log (
    audit_id        VARCHAR PRIMARY KEY,
    occurred_at     TIMESTAMP NOT NULL,
    actor           VARCHAR NOT NULL,   -- who
    action          VARCHAR NOT NULL,   -- what
    target          VARCHAR NOT NULL,   -- which record
    reason          VARCHAR,            -- why
    details         VARCHAR             -- JSON payload of the change
);
"""


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


@dataclass(frozen=True)
class PlateRunEntry:
    plate_barcode: str
    model_id: str
    layout_id: str
    seeded_date: date | None
    treated_date: date | None
    read_date: date | None
    operator: str
    notes: str


class Store:
    """Read/write access to the manual-entry database."""

    def __init__(self, path: str | Path = DEFAULT_STORE_PATH) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = duckdb.connect(str(self.path))
        self._connection.execute(SCHEMA)

    def close(self) -> None:
        self._connection.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    # -- audit ------------------------------------------------------------

    def record_audit(
        self,
        *,
        actor: str,
        action: str,
        target: str,
        reason: str | None = None,
        details: dict | None = None,
    ) -> str:
        audit_id = uuid.uuid4().hex
        self._connection.execute(
            "INSERT INTO audit_log (audit_id, occurred_at, actor, action, target, "
            "reason, details) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                audit_id,
                _now(),
                actor,
                action,
                target,
                reason,
                json.dumps(details, default=str) if details else None,
            ],
        )
        return audit_id

    def audit_trail(self, limit: int = 500):
        return self._connection.execute(
            "SELECT occurred_at, actor, action, target, reason, details "
            "FROM audit_log ORDER BY occurred_at DESC LIMIT ?",
            [limit],
        ).fetchdf()

    # -- plate runs -------------------------------------------------------

    def register_plate_run(self, entry: PlateRunEntry, *, actor: str) -> str:
        entry_id = uuid.uuid4().hex
        self._connection.execute(
            "INSERT INTO plate_run_entries (entry_id, plate_barcode, model_id, "
            "layout_id, seeded_date, treated_date, read_date, operator, notes, "
            "entered_by, entered_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                entry_id,
                entry.plate_barcode,
                entry.model_id,
                entry.layout_id,
                entry.seeded_date,
                entry.treated_date,
                entry.read_date,
                entry.operator,
                entry.notes,
                actor,
                _now(),
            ],
        )
        self.record_audit(
            actor=actor,
            action="register_plate_run",
            target=entry.plate_barcode,
            reason=entry.notes or None,
            details={
                "model_id": entry.model_id,
                "layout_id": entry.layout_id,
                "seeded_date": entry.seeded_date,
                "treated_date": entry.treated_date,
                "read_date": entry.read_date,
                "operator": entry.operator,
            },
        )
        return entry_id

    def registered_barcodes(self) -> set[str]:
        rows = self._connection.execute(
            "SELECT DISTINCT plate_barcode FROM plate_run_entries"
        ).fetchall()
        return {r[0] for r in rows}

    def plate_runs(self):
        return self._connection.execute(
            "SELECT plate_barcode, model_id, layout_id, seeded_date, treated_date, "
            "read_date, operator, notes, entered_by, entered_at "
            "FROM plate_run_entries ORDER BY entered_at DESC"
        ).fetchdf()

    # -- well exclusions --------------------------------------------------

    def exclude_well(
        self,
        *,
        plate_barcode: str,
        well_id: str,
        reason: str,
        actor: str,
        read_time: datetime | None = None,
    ) -> str:
        if not reason or not reason.strip():
            raise ValueError("a reason is required to exclude a well")
        exclusion_id = uuid.uuid4().hex
        self._connection.execute(
            "INSERT INTO well_exclusions (exclusion_id, plate_barcode, read_time, "
            "well_id, reason, excluded_by, excluded_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [exclusion_id, plate_barcode, read_time, well_id, reason.strip(), actor, _now()],
        )
        self.record_audit(
            actor=actor,
            action="exclude_well",
            target=f"{plate_barcode}:{well_id}",
            reason=reason.strip(),
            details={"read_time": read_time},
        )
        return exclusion_id

    def withdraw_exclusion(
        self, *, exclusion_id: str, actor: str, reason: str
    ) -> None:
        """Mark an exclusion withdrawn. Never deletes it.

        A deleted exclusion would leave no trace that a well was once removed
        from analysis, which is the thing the audit trail exists to prevent.
        """
        if not reason or not reason.strip():
            raise ValueError("a reason is required to withdraw an exclusion")
        row = self._connection.execute(
            "SELECT plate_barcode, well_id FROM well_exclusions WHERE exclusion_id = ?",
            [exclusion_id],
        ).fetchone()
        if row is None:
            raise KeyError(f"no such exclusion: {exclusion_id}")
        self._connection.execute(
            "UPDATE well_exclusions SET withdrawn = TRUE, withdrawn_by = ?, "
            "withdrawn_at = ?, withdrawn_reason = ? WHERE exclusion_id = ?",
            [actor, _now(), reason.strip(), exclusion_id],
        )
        self.record_audit(
            actor=actor,
            action="withdraw_exclusion",
            target=f"{row[0]}:{row[1]}",
            reason=reason.strip(),
            details={"exclusion_id": exclusion_id},
        )

    def active_exclusions(self, plate_barcode: str | None = None):
        sql = (
            "SELECT exclusion_id, plate_barcode, read_time, well_id, reason, "
            "excluded_by, excluded_at FROM well_exclusions WHERE NOT withdrawn"
        )
        params: list[object] = []
        if plate_barcode:
            sql += " AND plate_barcode = ?"
            params.append(plate_barcode)
        return self._connection.execute(sql + " ORDER BY excluded_at DESC", params).fetchdf()

    def excluded_well_ids(self, plate_barcode: str) -> set[str]:
        """Well IDs a technician has excluded on this plate, for overlaying."""
        rows = self._connection.execute(
            "SELECT DISTINCT well_id FROM well_exclusions "
            "WHERE plate_barcode = ? AND NOT withdrawn",
            [plate_barcode],
        ).fetchall()
        return {r[0] for r in rows}

    def exclusion_reasons(self, plate_barcode: str) -> dict[str, str]:
        rows = self._connection.execute(
            "SELECT well_id, reason FROM well_exclusions "
            "WHERE plate_barcode = ? AND NOT withdrawn ORDER BY excluded_at",
            [plate_barcode],
        ).fetchall()
        return {well_id: reason for well_id, reason in rows}
