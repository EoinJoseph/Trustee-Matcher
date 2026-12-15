"""Backfill charity_register.charity_contact_postcode from CCEW JSON.

One-shot script. After the d8e9f4a2b6c1 migration adds the
charity_contact_postcode column, existing rows have NULL. This
script streams publicextract.charity.json and UPDATEs each row's
postcode from the JSON's `charity_contact_postcode` field.

Run via:

    fly ssh console -a step-on-board-api
    cd /app/backend
    python ../scripts/backfill_charity_postcodes.py

Expected runtime: ~3-5 min for 397K rows at batch size 5000.

The postcode filter in charity_register_sql.py is NULL-tolerant so
running this is not blocking — but until it completes, tight-geo
filtering won't kick in for any charity (every postcode reads NULL
which the filter treats as "unknown, include").
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

# Make backend importable without packaging it.
_HERE = Path(__file__).resolve().parent
_BACKEND = _HERE.parent / "backend"
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))


def stream_json_array(path: Path):
    """Yield each record dict from a CCEW publicextract JSON file.

    Files are formatted as one record per line with leading/trailing
    array brackets — same shape that import_charity_register.py
    handles. Re-implemented here so this script has no dependency
    on that module (which lives in scripts/ too, but we want
    backfill to be standalone-runnable).
    """
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            s = line.strip()
            if not s:
                continue
            # First line might be "[{..."; strip the leading [
            if s.startswith("["):
                s = s[1:]
                if not s:
                    continue
            # Last line might be "...}]"; strip the trailing ]
            if s.endswith("]"):
                s = s[:-1]
                if not s:
                    continue
            # Continuation lines start with ","
            if s.startswith(","):
                s = s[1:].lstrip()
                if not s:
                    continue
            try:
                yield json.loads(s)
            except json.JSONDecodeError:
                continue


def main() -> int:
    from app.db import get_engine
    from sqlalchemy import text

    # CCEW publicextract files are downloaded to /app/data/raw by
    # register_bootstrap on first boot; if the script is run after
    # bootstrap completed, the .zip files have been removed but the
    # extracted .json files remain.
    data_dir = Path("/app/data/raw")
    if not data_dir.exists():
        # Fall back to the repo-relative data dir for local dev.
        data_dir = _HERE.parent / "data" / "raw"

    path = data_dir / "publicextract.charity.json"
    if not path.exists():
        # File was cleaned up after the original ingest. Re-trigger
        # the download via register_bootstrap's helper — that's the
        # same code path that runs on first boot, so we know it
        # handles all the edge cases (zip extraction, idempotency,
        # disk-space checks).
        print(
            f"{path.name} not found at {data_dir} — fetching CCEW "
            "publicextract from Charity Commission..."
        )
        _backend = Path("/app/backend")
        if not _backend.exists():
            _backend = _HERE.parent / "backend"
        for d in (_backend, _backend / "app" / "matcher"):
            if str(d) not in sys.path and d.exists():
                sys.path.insert(0, str(d))
        from register_bootstrap import _download_ccew
        _download_ccew()
        if not path.exists():
            print(
                f"ERROR: download completed but {path.name} still "
                f"missing. Inspect {data_dir} manually."
            )
            return 2
        print(f"Download complete. Resuming backfill from {path.name}.")

    engine = get_engine()
    started = time.time()
    batch: list[dict] = []
    BATCH_SIZE = 5000
    n_updated = 0
    n_seen = 0

    UPDATE_SQL = text(
        """
        UPDATE charity_register
           SET charity_contact_postcode = :postcode
         WHERE organisation_number = :organisation_number
        """
    )

    print(f"Backfilling postcodes from {path.name}"
          f" ({path.stat().st_size / 1e6:.0f} MB)")

    def flush():
        nonlocal n_updated, batch
        if not batch:
            return
        with engine.begin() as conn:
            conn.execute(UPDATE_SQL, batch)
        n_updated += len(batch)
        batch.clear()
        if n_updated % 50_000 == 0:
            print(f"  updated {n_updated:,} rows ({time.time() - started:.0f}s)")

    for row in stream_json_array(path):
        n_seen += 1
        org = row.get("organisation_number")
        postcode = row.get("charity_contact_postcode")
        if org is None:
            continue
        # Always update — even when postcode is null in the JSON,
        # so re-running this script after a fresh CCEW download
        # picks up any newly-registered postcodes.
        batch.append({
            "organisation_number": int(org),
            "postcode": (postcode.upper().strip() if postcode else None),
        })
        if len(batch) >= BATCH_SIZE:
            flush()

    flush()

    elapsed = time.time() - started
    print(f"\nDone: {n_updated:,} rows updated (saw {n_seen:,}) "
          f"in {elapsed:.0f}s")

    # Sanity stat: how many have non-null postcodes now?
    with engine.connect() as conn:
        non_null = conn.execute(
            text(
                "SELECT COUNT(*) FROM charity_register "
                "WHERE charity_contact_postcode IS NOT NULL"
            )
        ).scalar()
        total = conn.execute(
            text("SELECT COUNT(*) FROM charity_register")
        ).scalar()
    pct = (100 * non_null / total) if total else 0
    print(f"Coverage: {non_null:,} / {total:,} rows have postcodes "
          f"({pct:.1f}%)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
