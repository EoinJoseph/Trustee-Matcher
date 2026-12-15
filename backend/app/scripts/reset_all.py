"""
Reset the app to a clean slate: delete EVERY candidate (active and
archived) and EVERY organisation except the built-in "Unassigned".

Asked for by Jane Doe on 3 Nov 2026 ("delete all names and restart"),
scope confirmed by Eoin: everything, including organisations.

    python backend/app/scripts/reset_all.py            # dry run: shows what would go
    python backend/app/scripts/reset_all.py --confirm  # backs up, then deletes

On the server:

    fly ssh console -a step-on-board-api -C "python backend/app/scripts/reset_all.py"

What goes, per candidate (via app.db.candidate_delete): matches,
match runs, thumbs up/down feedback, shortlist items, matches CSVs, the
candidate row. Each id is tombstoned in `do_not_seed`, so the built-in
seeds (Robin, Casey) do NOT come back on the next deploy.

What stays: the "Unassigned" organisation, general feedback notes (their
candidate link is cleared), charity registers, source CSVs, score caches,
cost logs, sign-in records.

Before deleting, --confirm writes a JSON backup of every row it is about
to remove to outputs/reset_backup_<timestamp>.json on the persistent
volume. That file holds personal data: delete it once you're sure you
won't need it.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

_BACKEND = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(_BACKEND))

from app.db.candidate_delete import delete_candidate_cascade, remove_files  # noqa: E402
from app.db.models import (  # noqa: E402
    Candidate,
    GeneralFeedback,
    Match,
    MatchFeedback,
    MatchRun,
    Organisation,
    ShortlistItem,
)
from sqlalchemy import inspect as sa_inspect  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

KEEP_ORG = "unassigned"
ACTOR = "reset_all.py"
OUTPUTS = _BACKEND.parent / "outputs"


def _rows(db: Session, model) -> list[dict]:
    cols = [c.key for c in sa_inspect(model).mapper.column_attrs]
    return [{k: getattr(r, k) for k in cols} for r in db.query(model).all()]


def plan(db: Session) -> dict:
    return {
        "candidates": db.query(Candidate).count(),
        "organisations": db.query(Organisation).filter(Organisation.id != KEEP_ORG).count(),
        "matches": db.query(Match).count(),
        "match_runs": db.query(MatchRun).count(),
        "match_feedback": db.query(MatchFeedback).count(),
        "shortlist_items": db.query(ShortlistItem).count(),
    }


def write_backup(db: Session, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = out_dir / f"reset_backup_{stamp}.json"
    data = {
        "taken_at": stamp,
        "candidates": _rows(db, Candidate),
        "organisations": [r for r in _rows(db, Organisation) if r["id"] != KEEP_ORG],
        "match_feedback": _rows(db, MatchFeedback),
        "shortlist_items": _rows(db, ShortlistItem),
        "match_runs": _rows(db, MatchRun),
        "matches": _rows(db, Match),
        "general_feedback": _rows(db, GeneralFeedback),
    }
    path.write_text(json.dumps(data, default=str, indent=1), encoding="utf-8")
    return path


def run(db: Session, *, confirm: bool, out_dir: Path = OUTPUTS) -> dict:
    """Dry run unless confirm=True. Returns a summary dict."""
    summary: dict = {"plan": plan(db), "confirmed": confirm}
    if not confirm:
        return summary

    summary["backup"] = str(write_backup(db, out_dir))
    csvs: list[Path] = []
    for cand in db.query(Candidate).all():
        _, paths = delete_candidate_cascade(db, cand, actor=ACTOR)
        csvs.extend(paths)
    db.flush()
    orgs = db.query(Organisation).filter(Organisation.id != KEEP_ORG).delete(synchronize_session=False)
    db.commit()
    summary["organisations_deleted"] = orgs
    summary["csvs_removed"] = remove_files(csvs)
    summary["after"] = plan(db)
    return summary


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--confirm", action="store_true", help="actually delete (after writing a backup)")
    args = ap.parse_args(argv)

    from app.db import get_sessionmaker

    with get_sessionmaker()() as db:
        result = run(db, confirm=args.confirm)

    p = result["plan"]
    print("Reset: delete every candidate and organisation (keeps 'Unassigned').")
    print(f"  candidates       {p['candidates']}")
    print(f"  organisations    {p['organisations']}")
    print(f"  matches          {p['matches']}")
    print(f"  match runs       {p['match_runs']}")
    print(f"  thumbs feedback  {p['match_feedback']}")
    print(f"  shortlist items  {p['shortlist_items']}")
    if not args.confirm:
        print("\nDRY RUN: nothing deleted. Re-run with --confirm to back up and delete.")
        return 0
    a = result["after"]
    print(f"\nBackup written: {result['backup']}")
    print(f"Deleted. Left now: {a['candidates']} candidates, {a['organisations']} organisations "
          f"(plus Unassigned), {a['matches']} matches. CSVs removed: {result['csvs_removed']}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
