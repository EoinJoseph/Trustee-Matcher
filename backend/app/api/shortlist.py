"""
Shortlist endpoints (redesign, 3 Nov 2026).

    GET    /api/candidates/{id}/shortlist          → list, oldest first
    PUT    /api/candidates/{id}/shortlist          → add or update one item
    DELETE /api/candidates/{id}/shortlist?match_key=…&match_type=…

One shared list per candidate. PUT is idempotent on
(candidate_id, match_key, match_type): re-adding an item updates its
snapshot (title, score…) instead of creating a duplicate.
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.deps import current_user
from app.core.ownership import visible_candidate
from app.db import get_db
from app.db.models import Candidate, ShortlistItem

router = APIRouter(prefix="/api/candidates", tags=["shortlist"])

_MATCH_TYPES = {"advertised", "unadvertised"}


class ShortlistIn(BaseModel):
    match_key: str = Field(min_length=1, max_length=500)
    match_type: str
    title: str = Field(min_length=1, max_length=500)
    organisation: Optional[str] = Field(default=None, max_length=500)
    url: Optional[str] = Field(default=None, max_length=1000)
    score: Optional[int] = Field(default=None, ge=0, le=10)
    closing_date: Optional[str] = Field(default=None, max_length=100)
    note: Optional[str] = Field(default=None, max_length=2000)


def _candidate_or_404(candidate_id: str, db: Session, user: str) -> Candidate:
    # Someone else's candidate reads as unknown (per-user workspaces).
    candidate = visible_candidate(db, candidate_id, user)
    if candidate is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Unknown candidate {candidate_id!r}.")
    return candidate


def _serialise(row: ShortlistItem) -> dict:
    return {
        "match_key": row.match_key,
        "match_type": row.match_type,
        "title": row.title,
        "organisation": row.organisation,
        "url": row.url,
        "score": row.score,
        "closing_date": row.closing_date,
        "note": row.note,
        "added_by": row.added_by,
        "created_at": row.created_at.isoformat(),
    }


@router.get("/{candidate_id}/shortlist")
def list_shortlist(
    candidate_id: str,
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
) -> list[dict]:
    _candidate_or_404(candidate_id, db, user)
    rows = (
        db.query(ShortlistItem)
        .filter(ShortlistItem.candidate_id == candidate_id)
        .order_by(ShortlistItem.created_at, ShortlistItem.id)
        .all()
    )
    return [_serialise(r) for r in rows]


@router.put("/{candidate_id}/shortlist")
def upsert_shortlist_item(
    candidate_id: str,
    payload: ShortlistIn,
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
) -> dict:
    _candidate_or_404(candidate_id, db, user)
    if payload.match_type not in _MATCH_TYPES:
        raise HTTPException(422, "match_type must be 'advertised' or 'unadvertised'.")
    row = (
        db.query(ShortlistItem)
        .filter_by(candidate_id=candidate_id, match_key=payload.match_key, match_type=payload.match_type)
        .one_or_none()
    )
    if row is None:
        row = ShortlistItem(
            candidate_id=candidate_id,
            match_key=payload.match_key,
            match_type=payload.match_type,
            added_by=user,
            title=payload.title,
        )
        db.add(row)
    row.title = payload.title
    row.organisation = payload.organisation
    row.url = payload.url
    row.score = payload.score
    row.closing_date = payload.closing_date
    if payload.note is not None:
        row.note = payload.note
    db.commit()
    db.refresh(row)
    return _serialise(row)


@router.delete("/{candidate_id}/shortlist", status_code=status.HTTP_204_NO_CONTENT)
def remove_shortlist_item(
    candidate_id: str,
    match_key: str = Query(..., min_length=1, max_length=500),
    match_type: str = Query(...),
    db: Session = Depends(get_db),
    user: str = Depends(current_user),
) -> None:
    _candidate_or_404(candidate_id, db, user)
    row = (
        db.query(ShortlistItem)
        .filter_by(candidate_id=candidate_id, match_key=match_key, match_type=match_type)
        .one_or_none()
    )
    if row is not None:
        db.delete(row)
        db.commit()
