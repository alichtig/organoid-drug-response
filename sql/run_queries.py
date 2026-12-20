"""Run the Challenge 2 queries and write each result to ``outputs/sql/``.

Run with ``python -m sql.run_queries`` or ``docker compose run --rm sql``.

The database is opened **read-only**. ``data/genomics.duckdb`` is part of the
packet and is covered by ``data/MANIFEST.sha256``, which the reviewers verify on
a fresh clone, so the file must come out byte-identical.

I checked what a read-write open actually does: with DuckDB 2.0.1 a connection
that only runs SELECTs leaves the file unchanged and writes no WAL. So
read-only is not strictly required for the queries as written. It is used
anyway for two reasons. First, the packet file was created with DuckDB 1.1 and
``requirements.txt`` only sets a floor, so a reviewer may open it with a newer
release than I tested; a storage-format upgrade on a read-write open would
rewrite the file and fail the checksum. Second, it makes the guarantee
structural rather than dependent on every future query staying read-only.
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
from pathlib import Path

import duckdb

DEFAULT_DB = Path("data/genomics.duckdb")
DEFAULT_QUERY_DIR = Path("sql")
DEFAULT_OUTPUT_DIR = Path("outputs/sql")

#: q1.sql, q2.sql, ... in numeric order rather than lexicographic, so q10 would
#: sort after q9 rather than after q1.
_QUERY_PATTERN = re.compile(r"^q(\d+)\.sql$", re.IGNORECASE)


class QueryRunError(RuntimeError):
    """Raised when the queries cannot be run."""


def discover_queries(query_dir: Path) -> list[Path]:
    """Return ``qN.sql`` files sorted by their number."""
    found: list[tuple[int, Path]] = []
    for path in query_dir.iterdir():
        match = _QUERY_PATTERN.match(path.name)
        if match:
            found.append((int(match.group(1)), path))
    return [path for _, path in sorted(found)]


def run_query(
    connection: duckdb.DuckDBPyConnection, sql_path: Path, output_path: Path
) -> int:
    """Execute one query file and write its result as CSV. Returns row count."""
    statement = sql_path.read_text(encoding="utf-8")
    if not statement.strip():
        raise QueryRunError(f"{sql_path.name} is empty")

    cursor = connection.execute(statement)
    columns = [description[0] for description in cursor.description or []]
    rows = cursor.fetchall()

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(columns)
        writer.writerows(rows)
    return len(rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--database", type=Path, default=DEFAULT_DB)
    parser.add_argument("--query-dir", type=Path, default=DEFAULT_QUERY_DIR)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    args = parser.parse_args(argv)

    if not args.database.exists():
        print(f"error: database not found: {args.database}", file=sys.stderr)
        return 1
    if not args.query_dir.is_dir():
        print(f"error: query directory not found: {args.query_dir}", file=sys.stderr)
        return 1

    queries = discover_queries(args.query_dir)
    if not queries:
        print(
            f"error: no qN.sql files found in {args.query_dir}/",
            file=sys.stderr,
        )
        return 1

    # read_only: see the module docstring. Do not change this.
    connection = duckdb.connect(str(args.database), read_only=True)
    failures = 0
    try:
        print(f"DuckDB {duckdb.__version__}, reading {args.database} (read-only)")
        for sql_path in queries:
            output_path = args.output_dir / f"{sql_path.stem}.csv"
            try:
                count = run_query(connection, sql_path, output_path)
            except (duckdb.Error, QueryRunError) as exc:
                failures += 1
                print(f"  {sql_path.name:10} FAILED: {exc}", file=sys.stderr)
                continue
            print(f"  {sql_path.name:10} {count:>6} rows -> {output_path}")
    finally:
        connection.close()

    if failures:
        print(f"{failures} quer{'y' if failures == 1 else 'ies'} failed", file=sys.stderr)
        return 1
    print(f"wrote {len(queries)} result files to {args.output_dir}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
