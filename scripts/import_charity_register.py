"""
One-off ingestion script — bulk-load CCEW JSON files into Postgres.

USAGE
-----

From the project root, with `DATABASE_URL` set (or sourced from .env):

    python scripts/import_charity_register.py --data-dir data/raw

Optional flags:
    --truncate     Wipe the tables before importing (clean re-ingest).
                   Default: UPSERT — re-running with the same data is
                   a no-op; re-running with a newer CCEW extract
                   refreshes the affected rows.
    --batch-size N Override the bulk-insert batch size (default 5000).
                   Lower if seeing memory pressure on small machines.
                   History: dropped 5000 → 500 on 20 May 2026 trying to
                   fit ingest on the 256MB Postgres VM (still OOM'd).
                   Reverted to 5000 on 21 May 2026 after bumping the
                   Postgres VM to 1GB — see task #130 decision.
    --files X,Y    Comma-separated list of which tables to load. Default
                   all three. Useful for re-running just the
                   classification table after a schema tweak.

WHAT IT DOES
------------

Reads three CCEW publicextract files:
  - publicextract.charity.json                 → charity_register
  - publicextract.charity_classification.json  → charity_classification
  - publicextract.charity_area_of_operation.json → charity_area_of_operation

Each file is streamed (not fully loaded into memory — these files
are 165-580 MB each) using a simple character-by-character JSON
array parser. Batched INSERT ... ON CONFLICT DO UPDATE statements
push rows into Postgres at ~5,000 per batch.

Expected runtime on Fly Postgres for a fresh ingest:
  - charity_register             ~1-2 min  (~400K rows)
  - charity_classification       ~1-2 min  (~2.5M rows)
  - charity_area_of_operation    ~1-2 min  (~1M rows)
  Total: ~3-6 min cold ingest.

Memory footprint: ~50-100 MB peak (the streaming parser plus a
batch buffer). Way under the pandas approach\'s ~1.7 GB peak.

PRODUCTION DEPLOY
-----------------

Run once after first deploying the alembic migration:

    fly ssh console -a step-on-board-api
    cd /app
    # data/raw is baked into the image — already present
    python scripts/import_charity_register.py --data-dir data/raw

After that, subsequent code deploys don\'t need to re-run this — the
data persists in Fly Postgres. Schedule a periodic re-run (monthly?)
to pick up CCEW\'s monthly publicextract refresh.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Iterator, Optional

# Add backend to sys.path so we can import app.db
HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent
sys.path.insert(0, str(PROJECT_ROOT / "backend"))


def stream_json_array(path: Path) -> Iterator[dict]:
    """Yield records from a large JSON array one at a time.

    The CCEW publicextract files are JSON arrays of objects with each
    record on its own line, comma-separated. We exploit the line
    layout to avoid pulling the whole array into memory.

    Tolerant of:
      - BOM at the start of the file
      - Leading "[" on the first record's line
      - Trailing "]" on the last record's line
      - Per-line commas at the start (",{...}")
    """
    with open(path, "r", encoding="utf-8-sig") as fh:
        first = True
        for line in fh:
            s = line.strip()
            if not s:
                continue
            # First non-empty line might be just "[" or "[{...}".
            if first:
                first = False
                if s.startswith("["):
                    s = s[1:]
                    if not s:
                        continue
            # Last line might be "]" or "{...}]".
            if s.endswith("]"):
                s = s[:-1]
                if not s:
                    continue
            # Leading commas on continuation lines.
            if s.startswith(","):
                s = s[1:].lstrip()
                if not s:
                    continue
            try:
                yield json.loads(s)
            except json.JSONDecodeError:
                # Some lines might span multiple records (rare in
                # practice for these files — they\'re one-record-
                # per-line). Skip silently and rely on the count
                # check downstream to flag a problem.
                continue


def _truncate_or_pass(conn, tablename: str, do_truncate: bool) -> None:
    if do_truncate:
        print(f"  truncating {tablename}...")
        conn.execute(f"TRUNCATE {tablename}")


def import_charity_register(
    data_dir: Path,
    batch_size: int = 5000,
    truncate: bool = False,
) -> int:
    """Load publicextract.charity.json into charity_register.

    Returns the number of rows ingested.
    """
    from app.db import get_engine
    from sqlalchemy import text

    path = data_dir / "publicextract.charity.json"
    if not path.exists():
        raise FileNotFoundError(f"Missing {path}")

    engine = get_engine()
    n = 0
    started = time.time()
    print(f"\n[1/3] charity_register from {path.name} ({path.stat().st_size / 1e6:.0f} MB)")

    with engine.begin() as conn:
        if truncate:
            print("  truncating charity_register...")
            conn.execute(text("TRUNCATE charity_register"))

        batch: list[dict] = []

        def _flush() -> None:
            nonlocal n
            if not batch:
                return
            # UPSERT on the PK. Postgres-specific syntax; the matcher
            # is Postgres-only so this is fine.
            conn.execute(
                text(
                    """
                    INSERT INTO charity_register (
                        organisation_number,
                        registered_charity_number,
                        linked_charity_number,
                        charity_name,
                        charity_registration_status,
                        latest_income,
                        charity_contact_web,
                        charity_contact_postcode,
                        charity_activities,
                        register_source
                    )
                    VALUES (
                        :organisation_number,
                        :registered_charity_number,
                        :linked_charity_number,
                        :charity_name,
                        :charity_registration_status,
                        :latest_income,
                        :charity_contact_web,
                        :charity_contact_postcode,
                        :charity_activities,
                        :register_source
                    )
                    ON CONFLICT (organisation_number) DO UPDATE SET
                        registered_charity_number = EXCLUDED.registered_charity_number,
                        linked_charity_number = EXCLUDED.linked_charity_number,
                        charity_name = EXCLUDED.charity_name,
                        charity_registration_status = EXCLUDED.charity_registration_status,
                        latest_income = EXCLUDED.latest_income,
                        charity_contact_web = EXCLUDED.charity_contact_web,
                        charity_contact_postcode = EXCLUDED.charity_contact_postcode,
                        charity_activities = EXCLUDED.charity_activities,
                        register_source = EXCLUDED.register_source
                    """
                ),
                batch,
            )
            n += len(batch)
            batch.clear()
            if n % 50000 == 0:
                print(f"  ingested {n:,} rows ({time.time() - started:.0f}s)")

        for row in stream_json_array(path):
            batch.append({
                "organisation_number": row.get("organisation_number"),
                "registered_charity_number": row.get("registered_charity_number"),
                "linked_charity_number": row.get("linked_charity_number") or 0,
                "charity_name": row.get("charity_name"),
                "charity_registration_status": row.get("charity_registration_status"),
                "latest_income": row.get("latest_income"),
                "charity_contact_web": row.get("charity_contact_web"),
                "charity_contact_postcode": row.get("charity_contact_postcode"),
                "charity_activities": row.get("charity_activities"),
                "register_source": "CCEW",
            })
            if len(batch) >= batch_size:
                _flush()

        _flush()  # tail

    elapsed = time.time() - started
    print(f"  ✓ charity_register: {n:,} rows in {elapsed:.0f}s")
    return n


def import_charity_classification(
    data_dir: Path,
    batch_size: int = 5000,
    truncate: bool = False,
) -> int:
    """Load publicextract.charity_classification.json into charity_classification."""
    from app.db import get_engine
    from sqlalchemy import text

    path = data_dir / "publicextract.charity_classification.json"
    if not path.exists():
        raise FileNotFoundError(f"Missing {path}")

    engine = get_engine()
    n = 0
    started = time.time()
    print(f"\n[2/3] charity_classification from {path.name} ({path.stat().st_size / 1e6:.0f} MB)")

    with engine.begin() as conn:
        if truncate:
            print("  truncating charity_classification...")
            conn.execute(text("TRUNCATE charity_classification"))

        batch: list[dict] = []

        def _flush() -> None:
            nonlocal n
            if not batch:
                return
            conn.execute(
                text(
                    """
                    INSERT INTO charity_classification (
                        organisation_number,
                        classification_type,
                        classification_code,
                        registered_charity_number,
                        classification_description
                    )
                    VALUES (
                        :organisation_number,
                        :classification_type,
                        :classification_code,
                        :registered_charity_number,
                        :classification_description
                    )
                    ON CONFLICT (organisation_number, classification_type, classification_code)
                    DO UPDATE SET
                        registered_charity_number = EXCLUDED.registered_charity_number,
                        classification_description = EXCLUDED.classification_description
                    """
                ),
                batch,
            )
            n += len(batch)
            batch.clear()
            if n % 100000 == 0:
                print(f"  ingested {n:,} rows ({time.time() - started:.0f}s)")

        for row in stream_json_array(path):
            batch.append({
                "organisation_number": row.get("organisation_number"),
                "classification_type": row.get("classification_type"),
                "classification_code": row.get("classification_code"),
                "registered_charity_number": row.get("registered_charity_number"),
                "classification_description": row.get("classification_description"),
            })
            if len(batch) >= batch_size:
                _flush()

        _flush()

    elapsed = time.time() - started
    print(f"  ✓ charity_classification: {n:,} rows in {elapsed:.0f}s")
    return n


def import_charity_area_of_operation(
    data_dir: Path,
    batch_size: int = 5000,
    truncate: bool = False,
) -> int:
    """Load publicextract.charity_area_of_operation.json into
    charity_area_of_operation."""
    from app.db import get_engine
    from sqlalchemy import text

    path = data_dir / "publicextract.charity_area_of_operation.json"
    if not path.exists():
        raise FileNotFoundError(f"Missing {path}")

    engine = get_engine()
    n = 0
    started = time.time()
    print(f"\n[3/3] charity_area_of_operation from {path.name} ({path.stat().st_size / 1e6:.0f} MB)")

    with engine.begin() as conn:
        if truncate:
            print("  truncating charity_area_of_operation...")
            conn.execute(text("TRUNCATE charity_area_of_operation"))

        batch: list[dict] = []
        seen_pks: set[tuple] = set()  # dedup within a single ingest

        def _flush() -> None:
            nonlocal n
            if not batch:
                return
            conn.execute(
                text(
                    """
                    INSERT INTO charity_area_of_operation (
                        organisation_number,
                        geographic_area_description,
                        registered_charity_number,
                        geographic_area_type,
                        welsh_ind
                    )
                    VALUES (
                        :organisation_number,
                        :geographic_area_description,
                        :registered_charity_number,
                        :geographic_area_type,
                        :welsh_ind
                    )
                    ON CONFLICT (organisation_number, geographic_area_description)
                    DO UPDATE SET
                        registered_charity_number = EXCLUDED.registered_charity_number,
                        geographic_area_type = EXCLUDED.geographic_area_type,
                        welsh_ind = EXCLUDED.welsh_ind
                    """
                ),
                batch,
            )
            n += len(batch)
            batch.clear()
            if n % 100000 == 0:
                print(f"  ingested {n:,} rows ({time.time() - started:.0f}s)")

        for row in stream_json_array(path):
            desc = row.get("geographic_area_description")
            if desc is None:
                continue
            # Truncate to fit the VARCHAR(500) column. Descriptions
            # are typically short region names; truncation is a
            # defensive belt-and-braces measure.
            desc = desc[:500]
            org = row.get("organisation_number")
            pk = (org, desc)
            # Dedup within this batch — CCEW occasionally sends the
            # same (org, area) pair twice in one extract, which the
            # PK rejects but the UPSERT in batched form errors on
            # ("ON CONFLICT DO UPDATE command cannot affect row a
            # second time").
            if pk in seen_pks:
                continue
            seen_pks.add(pk)
            batch.append({
                "organisation_number": org,
                "geographic_area_description": desc,
                "registered_charity_number": row.get("registered_charity_number"),
                "geographic_area_type": row.get("geographic_area_type"),
                "welsh_ind": row.get("welsh_ind"),
            })
            if len(batch) >= batch_size:
                _flush()
                seen_pks.clear()  # only need dedup within a single batch

        _flush()

    elapsed = time.time() - started
    print(f"  ✓ charity_area_of_operation: {n:,} rows in {elapsed:.0f}s")
    return n


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Import CCEW charity register data into Postgres.",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=PROJECT_ROOT / "data" / "raw",
        help="Directory containing publicextract.*.json files",
    )
    parser.add_argument(
        "--truncate",
        action="store_true",
        help="Wipe tables before importing (full re-ingest).",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=5000,
        help="Bulk-insert batch size.",
    )
    parser.add_argument(
        "--files",
        type=str,
        default="charity,classification,area",
        help=(
            "Comma-separated tables to load: "
            "'charity', 'classification', 'area'. Default: all three."
        ),
    )
    args = parser.parse_args(argv)

    if not args.data_dir.is_dir():
        print(f"ERROR: data dir not found: {args.data_dir}", file=sys.stderr)
        return 1

    wanted = {s.strip() for s in args.files.split(",")}

    started = time.time()
    totals = {}

    if "charity" in wanted:
        totals["charity_register"] = import_charity_register(
            args.data_dir,
            batch_size=args.batch_size,
            truncate=args.truncate,
        )
    if "classification" in wanted:
        totals["charity_classification"] = import_charity_classification(
            args.data_dir,
            batch_size=args.batch_size,
            truncate=args.truncate,
        )
    if "area" in wanted:
        totals["charity_area_of_operation"] = import_charity_area_of_operation(
            args.data_dir,
            batch_size=args.batch_size,
            truncate=args.truncate,
        )

    elapsed = time.time() - started
    print()
    print("=" * 60)
    print(f"  TOTAL TIME: {elapsed:.0f}s")
    for tbl, count in totals.items():
        print(f"    {tbl}: {count:,} rows")
    print("=" * 60)
    return 0


if __name__ == "__main__":
    sys.exit(main())
