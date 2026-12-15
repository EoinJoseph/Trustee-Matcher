"""
Delete a candidate and everything that hangs off them (3 Nov 2026).

Shared by the admin DELETE endpoint and `app/scripts/reset_all.py` so
there is exactly one definition of "everything that hangs off a
candidate". Before this, the endpoint forgot `shortlist_items`, so
deleting a candidate who had shortlisted roles hit the foreign key and
failed.

Order is leaf tables first, so no foreign key trips:
    match_feedback → shortlist_items → matches → match_runs
    → do_not_seed tombstone → candidate row

`general_feedback.candidate_id` is ON DELETE SET NULL, so general notes
survive with the candidate link cleared.

The caller commits, then calls `remove_files` on the returned paths:
CSV cleanup is best-effort and must never roll back a DB delete.
"""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import delete as sa_delete
from sqlalchemy.orm import Session

from app.db.models import Candidate, DoNotSeed, Match, MatchFeedback, MatchRun, ShortlistItem

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent.parent


def delete_candidate_cascade(db: Session, candidate: Candidate, *, actor: str) -> tuple[dict, list[Path]]:
    """Delete `candidate` and its dependants. Does NOT commit.

    Returns (counts, csv_paths). Tombstones the id in `do_not_seed` so
    the startup seed never brings a built-in candidate (Robin, Casey)
    back.
    """
    cid = candidate.id
    counts = {
        "match_feedback": db.execute(sa_delete(MatchFeedback).where(MatchFeedback.candidate_id == cid)).rowcount or 0,
        "shortlist_items": db.execute(sa_delete(ShortlistItem).where(ShortlistItem.candidate_id == cid)).rowcount or 0,
        "matches": db.execute(sa_delete(Match).where(Match.candidate_id == cid)).rowcount or 0,
        "match_runs": db.execute(sa_delete(MatchRun).where(MatchRun.candidate_id == cid)).rowcount or 0,
    }

    tomb = db.get(DoNotSeed, cid)
    if tomb is None:
        db.add(DoNotSeed(candidate_id=cid, deleted_by=actor))
    else:
        tomb.deleted_by = actor

    csv_paths: list[Path] = []
    for path_str in (candidate.matches_csv_path, candidate.advertised_matches_csv_path):
        if path_str:
            p = Path(path_str)
            csv_paths.append(p if p.is_absolute() else _PROJECT_ROOT / p)

    db.delete(candidate)
    return counts, csv_paths


def remove_files(paths: list[Path]) -> int:
    """Best-effort unlink. Returns how many files were removed."""
    removed = 0
    for p in paths:
        try:
            if p.exists():
                p.unlink()
                removed += 1
        except OSError:
            pass
    return removed
