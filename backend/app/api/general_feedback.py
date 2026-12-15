"""
General feedback inbox.

Distinct from `app.api.feedback` (which handles per-match thumbs
on a specific candidate's match) and `app.api.sources` (which
handles source recommendations submitted from the Sources panel).
This module owns the catch-all free-text feedback channel — bugs,
feature requests, surprises, anything researchers want to surface.

Lifecycle:
    1. Any authenticated researcher submits via the floating
       "Send feedback" button (POST /api/feedback/general).
    2. Admin sees an unread count in the header (GET unread_count)
       and opens /admin/feedback to review.
    3. Admin marks items as actioned (PATCH) or deletes spam
       (DELETE).

Endpoints:
    POST   /api/feedback/general              — any authed user
    GET    /api/feedback/general              — admin only
    PATCH  /api/feedback/general/{id}         — admin only
    DELETE /api/feedback/general/{id}         — admin only
    GET    /api/feedback/general/unread_count — admin only
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.deps import current_admin, current_user
from app.db import get_db
from app.db.models import Candidate, GeneralFeedback

router = APIRouter(prefix="/api/feedback/general", tags=["general-feedback"])


# Allowed status values, kept here so the API + tests share one
# source of truth.
_ALLOWED_STATUSES = {"new", "actioned"}
_MAX_TEXT_LEN = 5000
_MAX_NOTES_LEN = 5000


# -----------------------------------------------------------
# Pydantic models
# -----------------------------------------------------------


class GeneralFeedbackCreate(BaseModel):
    """Body for POST /api/feedback/general — submit new feedback."""

    text: str = Field(
        min_length=1,
        max_length=_MAX_TEXT_LEN,
        description="The free-text feedback. Required.",
    )
    page_url: Optional[str] = Field(
        default=None,
        max_length=500,
        description=(
            "Optional. The page path the researcher was on when "
            "submitting (e.g. '/candidates/casey'). Captured by the "
            "frontend from window.location.pathname so the admin has "
            "context without the researcher having to describe it."
        ),
    )
    candidate_id: Optional[str] = Field(
        default=None,
        max_length=64,
        description=(
            "Optional. The candidate slug if the researcher was on a "
            "candidate page. Frontend parses from the URL."
        ),
    )


class GeneralFeedbackUpdate(BaseModel):
    """Body for PATCH /api/feedback/general/{id} — admin updates.

    Either field may be omitted; only the supplied fields are applied
    (PATCH semantics).
    """

    status: Optional[str] = Field(
        default=None,
        description="'new' or 'actioned'.",
    )
    admin_notes: Optional[str] = Field(
        default=None,
        max_length=_MAX_NOTES_LEN,
        description=(
            "Free-text notes the admin wants to keep on the item "
            "(why it was actioned, follow-up plan, etc.)."
        ),
    )


class GeneralFeedbackResponse(BaseModel):
    """Shape returned by GET / PATCH / POST endpoints."""

    id: int
    user_email: str
    text: str
    page_url: Optional[str]
    candidate_id: Optional[str]
    candidate_name: Optional[str]  # joined in for admin convenience
    status: str
    admin_notes: Optional[str]
    created_at: str
    updated_at: str


# -----------------------------------------------------------
# Helpers
# -----------------------------------------------------------


def _serialise(row: GeneralFeedback, candidate_name: Optional[str] = None) -> dict:
    """Convert a GeneralFeedback row to the JSON shape we send on
    the wire. ISO timestamps so the frontend can localise.
    """
    return {
        "id": row.id,
        "user_email": row.user_email,
        "text": row.text,
        "page_url": row.page_url,
        "candidate_id": row.candidate_id,
        "candidate_name": candidate_name,
        "status": row.status,
        "admin_notes": row.admin_notes,
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
    }


def _candidate_name_lookup(
    db: Session, candidate_ids: list[str]
) -> dict[str, str]:
    """Bulk-fetch candidate display names for the admin list view.
    Returns {candidate_id: name} for all ids present in the DB; ids
    missing from the DB (deleted candidates whose feedback survived
    via ON DELETE SET NULL) are simply absent from the result.
    """
    if not candidate_ids:
        return {}
    rows = (
        db.query(Candidate.id, Candidate.name)
        .filter(Candidate.id.in_(candidate_ids))
        .all()
    )
    return {cid: name for cid, name in rows}


# -----------------------------------------------------------
# Routes
# -----------------------------------------------------------


@router.post("", status_code=status.HTTP_201_CREATED)
def submit_general_feedback(
    body: GeneralFeedbackCreate,
    user: str = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Submit one piece of general feedback.

    Open to any authenticated researcher. Server-side fields
    (`user_email`, `created_at`) are captured from the auth context
    rather than the request body so attribution can't be spoofed.
    """
    # candidate_id is optional; if the client sent a stale / unknown
    # one (e.g. researcher submitted from a candidate page that was
    # then deleted in another tab), drop the FK rather than 400ing —
    # the comment itself is still actionable.
    candidate_id = body.candidate_id
    if candidate_id is not None:
        exists = db.get(Candidate, candidate_id) is not None
        if not exists:
            candidate_id = None

    row = GeneralFeedback(
        user_email=user,
        text=body.text.strip(),
        page_url=body.page_url,
        candidate_id=candidate_id,
        status="new",
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return _serialise(row)


@router.get("")
def list_general_feedback(
    admin: str = Depends(current_admin),  # noqa: ARG001 — auth gate
    status_filter: str = Query(
        "open",
        alias="status",
        description=(
            "'new' | 'actioned' | 'all' | 'open' (default — same as "
            "'new', kept as an alias for the UI's 'Show new only' toggle)."
        ),
    ),
    db: Session = Depends(get_db),
) -> dict:
    """Admin inbox — list general feedback, newest first.

    Default returns only `status='new'` items so the admin's inbox
    shows the actionable stuff. Pass `?status=all` to see actioned
    rows too.
    """
    query = db.query(GeneralFeedback)

    if status_filter == "open" or status_filter == "new":
        query = query.filter(GeneralFeedback.status == "new")
    elif status_filter == "actioned":
        query = query.filter(GeneralFeedback.status == "actioned")
    elif status_filter == "all":
        pass  # no filter
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Invalid status filter {status_filter!r}. "
                f"Use 'new' | 'actioned' | 'all'."
            ),
        )

    rows = query.order_by(GeneralFeedback.created_at.desc()).all()

    name_lookup = _candidate_name_lookup(
        db, [r.candidate_id for r in rows if r.candidate_id]
    )

    return {
        "count": len(rows),
        "feedback": [
            _serialise(
                r,
                candidate_name=(
                    name_lookup.get(r.candidate_id) if r.candidate_id else None
                ),
            )
            for r in rows
        ],
    }


@router.get("/unread_count")
def unread_count(
    admin: str = Depends(current_admin),  # noqa: ARG001 — auth gate
    db: Session = Depends(get_db),
) -> dict:
    """Count of `status='new'` feedback items.

    Polled by the admin header every 60s to drive the badge.
    Returns 0 when there's nothing pending so the badge can hide.
    """
    count = (
        db.query(GeneralFeedback)
        .filter(GeneralFeedback.status == "new")
        .count()
    )
    return {"count": count}


@router.patch("/{feedback_id}")
def update_general_feedback(
    feedback_id: int,
    body: GeneralFeedbackUpdate,
    admin: str = Depends(current_admin),  # noqa: ARG001 — auth gate
    db: Session = Depends(get_db),
) -> dict:
    """Admin updates one feedback row (status flip and/or notes)."""
    row = db.get(GeneralFeedback, feedback_id)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Feedback {feedback_id} not found.",
        )

    # PATCH semantics: only apply the fields the client actually sent.
    if body.status is not None:
        if body.status not in _ALLOWED_STATUSES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Invalid status {body.status!r}. "
                    f"Allowed: {sorted(_ALLOWED_STATUSES)}."
                ),
            )
        row.status = body.status

    if body.admin_notes is not None:
        # Empty string explicitly clears the notes (different from
        # "not sent"). model_dump would conflate those — Pydantic
        # gives us Optional[str], so an empty string is intentional.
        row.admin_notes = body.admin_notes or None

    db.commit()
    db.refresh(row)

    candidate_name = None
    if row.candidate_id:
        c = db.get(Candidate, row.candidate_id)
        candidate_name = c.name if c else None

    return _serialise(row, candidate_name=candidate_name)


@router.delete("/{feedback_id}")
def delete_general_feedback(
    feedback_id: int,
    admin: str = Depends(current_admin),  # noqa: ARG001 — auth gate
    db: Session = Depends(get_db),
) -> dict:
    """Hard delete. For spam or accidental duplicates.

    Idempotent — deleting an already-deleted row returns
    `{deleted: False}` rather than 404 so a double-click is harmless.
    """
    row = db.get(GeneralFeedback, feedback_id)
    if row is None:
        return {"deleted": False}
    db.delete(row)
    db.commit()
    return {"deleted": True, "id": feedback_id}
