"""
Feedback API routes.

Captures structured researcher feedback on individual matches so the
matcher gets sharper through real use rather than through pre-release
guessing. Each row in `match_feedback` is one researcher's
thumbs-up / thumbs-down on one (candidate, charity, match_type) tuple,
optionally with a free-text comment explaining why.

Why this exists:
    The first round of researcher use will surface "you missed this
    obvious one" / "this top match is wrong because…". Without a
    structured place to log that, every signal lives in scattered
    Slack messages and gets lost. With this, every rating is one
    row we can later mine: tune the prompt against the down-votes,
    ship the up-vote charities into a "researcher-confirmed
    matches" view, drive product roadmap decisions on real data.

Endpoints:

    GET    /api/candidates/{candidate_id}/feedback
                                              → all feedback for one
                                                candidate (every match,
                                                every researcher)
    PUT    /api/candidates/{candidate_id}/feedback
                                              → upsert one rating
    DELETE /api/candidates/{candidate_id}/feedback?match_type=...&charity_number=...
                                              → remove a rating

`charity_number` lives in the query string rather than the URL path
because for advertised matches it carries the role's URL — and URLs
contain forward slashes which Starlette decodes from `%2F` back to
literal `/` before route matching, breaking path-segment matching
entirely. Query string is path-safe regardless of value.

All routes require an authenticated researcher; ratings are scoped
to the signed-in researcher's email so one researcher can't overwrite
another's view of the same match.
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.deps import current_user
from app.core.ownership import visible_candidate
from app.db import get_db
from app.db.models import Candidate, Match, MatchFeedback

router = APIRouter(prefix="/api/candidates", tags=["feedback"])


# -----------------------------------------------------------
# Request / response models
# -----------------------------------------------------------

# Allowed values are kept in module-level sets so the API and tests
# share one source of truth and adding a new rating tier (e.g. a
# "maybe" middle option later) is a one-line change.
ALLOWED_RATINGS = {"up", "down"}
ALLOWED_MATCH_TYPES = {"advertised", "unadvertised"}


class FeedbackUpsert(BaseModel):
    """Body for PUT /feedback — create or update one rating."""

    charity_number: str = Field(
        min_length=1,
        max_length=500,
        description=(
            "Stable identity for the match. For unadvertised rows this "
            "is the registered_charity_number from the matches CSV. "
            "For advertised rows, the role's URL — the advertised CSV "
            "doesn't carry a charity number directly. 500-char limit "
            "accommodates long URLs."
        ),
    )
    match_type: str = Field(
        description="'advertised' or 'unadvertised'.",
    )
    rating: str = Field(
        description="'up' or 'down'.",
    )
    comment: Optional[str] = Field(
        default=None,
        max_length=2000,
        description=(
            "Free-text reason for the rating. Worth more than the "
            "thumb itself for diagnosing matcher gaps later."
        ),
    )


class FeedbackOut(BaseModel):
    """Response shape for a single feedback row."""

    charity_number: str
    match_type: str
    rating: str
    comment: Optional[str]
    user_email: str
    created_at: str
    updated_at: str


# -----------------------------------------------------------
# Helpers
# -----------------------------------------------------------

def _ensure_candidate_exists(candidate_id: str, db: Session, user: str) -> Candidate:
    """Look up the candidate or 404. All feedback endpoints need this
    gate so we never write rows pointing at a non-existent candidate.
    """
    # Someone else's candidate reads as unknown (per-user workspaces).
    candidate = visible_candidate(db, candidate_id, user)
    if candidate is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown candidate {candidate_id!r}.",
        )
    return candidate


def _serialise(row: MatchFeedback) -> dict:
    """Convert a MatchFeedback row into the JSON shape we send on the
    wire. ISO timestamps so the frontend can localise; plain dict so
    FastAPI doesn't re-serialise through Pydantic again.
    """
    return {
        "charity_number": row.charity_number,
        "match_type": row.match_type,
        "rating": row.rating,
        "comment": row.comment,
        "user_email": row.user_email,
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
    }


# -----------------------------------------------------------
# Routes
# -----------------------------------------------------------

@router.get("/{candidate_id}/feedback")
def list_feedback(
    candidate_id: str,
    user: str = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Return all feedback rows for one candidate.

    Returns every researcher's ratings, not just the caller's — the
    frontend may show "another researcher rated this up" once we
    have multi-user dynamics. For now there's typically one row per
    match per session.
    """
    _ensure_candidate_exists(candidate_id, db, user)
    rows = (
        db.query(MatchFeedback)
        .filter(MatchFeedback.candidate_id == candidate_id)
        .order_by(MatchFeedback.updated_at.desc())
        .all()
    )
    return {
        "candidate": candidate_id,
        "feedback": [_serialise(r) for r in rows],
    }


@router.put("/{candidate_id}/feedback")
def upsert_feedback(
    candidate_id: str,
    body: FeedbackUpsert,
    user: str = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Create or update one researcher's rating on one match.

    Idempotent on (user_email, candidate_id, charity_number,
    match_type) — if a row already exists for that key, it gets
    updated; otherwise a new row is inserted. Either way the
    response shape is the same.
    """
    _ensure_candidate_exists(candidate_id, db, user)

    if body.match_type not in ALLOWED_MATCH_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Invalid match_type {body.match_type!r}. "
                f"Allowed: {sorted(ALLOWED_MATCH_TYPES)}."
            ),
        )

    if body.rating not in ALLOWED_RATINGS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Invalid rating {body.rating!r}. "
                f"Allowed: {sorted(ALLOWED_RATINGS)}."
            ),
        )

    existing = (
        db.query(MatchFeedback)
        .filter(
            MatchFeedback.user_email == user,
            MatchFeedback.candidate_id == candidate_id,
            MatchFeedback.charity_number == body.charity_number,
            MatchFeedback.match_type == body.match_type,
        )
        .one_or_none()
    )

    # Phase 5c — populate the soft FK to `matches.id` when a
    # corresponding row exists. Feedback's `charity_number` column is
    # the same identity field as `Match.match_key` (registered
    # charity number for unadvertised, role URL for advertised), so
    # this is a direct lookup. None is fine — feedback predating the
    # backfill, or referring to a charity not yet matched, simply
    # doesn't get an FK populated.
    match_row = (
        db.query(Match)
        .filter(
            Match.candidate_id == candidate_id,
            Match.match_type == body.match_type,
            Match.match_key == body.charity_number,
        )
        .one_or_none()
    )
    match_id = match_row.id if match_row else None

    if existing is None:
        row = MatchFeedback(
            user_email=user,
            candidate_id=candidate_id,
            charity_number=body.charity_number,
            match_type=body.match_type,
            rating=body.rating,
            comment=body.comment,
            match_id=match_id,
        )
        db.add(row)
    else:
        existing.rating = body.rating
        existing.comment = body.comment
        # Re-resolve the match_id on every upsert — the matcher may
        # have re-run between feedback writes, replacing the match
        # row pointer. This keeps the FK self-healing without any
        # background sweep.
        existing.match_id = match_id
        row = existing

    db.commit()
    db.refresh(row)
    return _serialise(row)


@router.delete("/{candidate_id}/feedback")
def delete_feedback(
    candidate_id: str,
    match_type: str = Query(
        ...,
        description="'advertised' or 'unadvertised'.",
    ),
    charity_number: str = Query(
        ...,
        description=(
            "Stable identity for the match (charity number for "
            "unadvertised, role URL for advertised). Query parameter "
            "rather than path segment so advertised URLs with slashes "
            "round-trip cleanly — Starlette decodes %2F in path "
            "segments before route matching, breaking the route."
        ),
    ),
    user: str = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Remove a rating. Idempotent — deleting a non-existent rating
    returns 204-equivalent (deleted=False) rather than 404 so the
    frontend's "clear my rating" button works without retry-on-error
    logic.

    A researcher can only delete their OWN ratings; the user_email
    filter on the query enforces this without needing a separate
    auth check.
    """
    _ensure_candidate_exists(candidate_id, db, user)

    if match_type not in ALLOWED_MATCH_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid match_type {match_type!r}.",
        )

    row = (
        db.query(MatchFeedback)
        .filter(
            MatchFeedback.user_email == user,
            MatchFeedback.candidate_id == candidate_id,
            MatchFeedback.charity_number == charity_number,
            MatchFeedback.match_type == match_type,
        )
        .one_or_none()
    )

    if row is None:
        return {"deleted": False}

    db.delete(row)
    db.commit()
    return {"deleted": True}
