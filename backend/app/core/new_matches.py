"""
New close matches (27 Nov 2026).

When a recruiter-website run finds a role the candidate didn't have
before and it scores 8/10 (80%) or more, the researcher is told: a
notice on Home ("1 new close match") and a "New" badge on the card.

How: every advertised run replaces the candidate's match rows
(matches_persistence.replace_matches_for_run). Before replacing, we
remember when each role was first seen; afterwards each row's payload
carries `_first_seen_at` and `_new_role` (true only when the role
wasn't there before and the candidate already had results, so a brand
new candidate's first run isn't one big wall of "new").
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Iterable, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

CLOSE_SCORE = 8  # 0-10 scale, i.e. 80%


def remember_first_seen(db: Session, candidate_id: str, match_type: str) -> dict[str, str]:
    """{match_key: first_seen_iso} for the rows about to be replaced."""
    from app.db.models import Match

    out = {}
    for m in db.execute(
        select(Match).where(Match.candidate_id == candidate_id, Match.match_type == match_type)
    ).scalars():
        p = m.payload_json or {}
        out[m.match_key] = p.get("_first_seen_at") or (m.created_at.isoformat() if m.created_at else "")
    return out


def stamp_new_rows(db: Session, candidate_id: str, match_type: str, before: dict[str, str]) -> int:
    """Carry first-seen times across the replace; flag roles that are new.
    Returns how many close matches are new in this run."""
    from app.db.models import Match

    now = datetime.now(timezone.utc).isoformat()
    had_results = bool(before)
    new_close = 0
    for m in db.execute(
        select(Match).where(Match.candidate_id == candidate_id, Match.match_type == match_type)
    ).scalars():
        p = dict(m.payload_json or {})
        is_new = had_results and m.match_key not in before
        p["_first_seen_at"] = before.get(m.match_key) or now
        p["_new_role"] = is_new
        m.payload_json = p
        if is_new and (m.match_score or 0) >= CLOSE_SCORE:
            new_close += 1
    db.flush()
    return new_close


def _when(iso: Optional[str]) -> Optional[datetime]:
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def is_new_close(payload: dict, score: Optional[int], since: Optional[datetime]) -> bool:
    """A new role scoring 80%+ that appeared after `since` (None = ever)."""
    if not payload.get("_new_role") or (score or 0) < CLOSE_SCORE:
        return False
    seen = _when(payload.get("_first_seen_at"))
    if seen is None:
        return False
    if since is not None and since.tzinfo is None:
        since = since.replace(tzinfo=timezone.utc)
    return since is None or seen > since


def for_candidates(db: Session, candidates: Iterable) -> dict[str, list[dict]]:
    """New close matches since each candidate was last opened, best first."""
    from app.db.models import Match

    cands = {c.id: c for c in candidates if c.archived_at is None}
    if not cands:
        return {}
    out: dict[str, list[dict]] = {}
    rows = db.execute(
        select(Match).where(
            Match.candidate_id.in_(list(cands)),
            Match.match_type == "advertised",
            Match.match_score >= CLOSE_SCORE,
        )
    ).scalars()
    for m in rows:
        p = m.payload_json or {}
        if is_new_close(p, m.match_score, cands[m.candidate_id].last_opened_at):
            out.setdefault(m.candidate_id, []).append({
                "role_title": p.get("role_title") or "Trustee",
                "charity_name": p.get("charity_name") or m.charity_name,
                "match_score": m.match_score,
                "role_url": p.get("role_url"),
            })
    for v in out.values():
        v.sort(key=lambda r: -(r["match_score"] or 0))
    return out
