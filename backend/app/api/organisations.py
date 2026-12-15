"""Organisations / cohorts API (task #138).

Each candidate belongs to exactly one organisation. Researchers
work with cohorts (e.g. "Google", "Barclays") rather than scrolling
a flat list of candidates. The "unassigned" org acts as the
fallback bucket.

Endpoints:
  GET    /api/organisations              — list all orgs + candidate count
  POST   /api/organisations              — create an org
  GET    /api/organisations/{org_id}     — get one org + its candidates
  PATCH  /api/organisations/{org_id}     — update name / logo_color
  DELETE /api/organisations/{org_id}     — delete (moves candidates to
                                            'unassigned' first, refuses
                                            to delete 'unassigned' itself)

Auth: every endpoint requires a valid session cookie. Domain-allow-
list at the auth layer is sufficient — no per-org permissions yet
because TU has one shared team. If multi-tenancy ever lands, the
permissions go here.
"""
from __future__ import annotations

import re
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.core.deps import current_user
from app.core.ownership import can_see, is_admin, norm, visible_organisation
from app.db import get_db
from app.db.models import Candidate, Organisation

router = APIRouter(prefix="/api/organisations", tags=["organisations"])

# "unassigned" is special — seeded by migration, used as the fallback
# bucket for candidates whose org was deleted or who haven't been
# classified yet. Can't be deleted, can't be renamed via the API
# (we'd lose the FK target), but the display name CAN be updated.
UNASSIGNED_ORG_ID = "unassigned"

# Slug rules: lowercase ASCII letters + digits + hyphens, 1-64 chars.
# Matches the pattern we use for candidate ids so URLs stay
# consistent.
_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

# Allowed MIME prefixes for the optional org logo image. Data URLs
# only — no remote URLs (avoids SSRF / hot-link concerns). Cap at
# ~280KB after base64 encoding (~200KB binary). Researcher uploads
# brand logos, not photos; this is plenty.
_ALLOWED_LOGO_MIME = (
    "data:image/png;",
    "data:image/jpeg;",
    "data:image/jpg;",
    "data:image/gif;",
    "data:image/webp;",
    "data:image/svg+xml;",
)
_MAX_LOGO_IMAGE_LEN = 300_000


def _validate_logo_image(v):
    """Shared validator for OrganisationCreate.logo_image and
    OrganisationUpdate.logo_image. Empty string -> None so the
    PATCH endpoint can clear an existing logo by submitting "".
    """
    if v is None or v == "":
        return None
    if not v.startswith(_ALLOWED_LOGO_MIME):
        raise ValueError(
            "logo_image must be a data URL "
            "(data:image/png;base64,...). Allowed types: PNG, JPEG, "
            "GIF, WebP, SVG."
        )
    if len(v) > _MAX_LOGO_IMAGE_LEN:
        raise ValueError(
            "logo_image too large — please upload an image "
            "under 200KB."
        )
    return v


def _slugify(name: str) -> str:
    """Convert a display name to a URL-safe slug.

    "Google" -> "google", "Barclays Group" -> "barclays-group",
    "Q4 '26 cohort" -> "q4-26-cohort". Defensive about edge cases:
    drops anything non-alphanumeric, collapses runs of hyphens,
    strips trailing/leading hyphens. Caller is responsible for
    handling collisions (the create endpoint checks).
    """
    lowered = name.lower().strip()
    # Replace runs of non-alphanumeric with single hyphens.
    slug = re.sub(r"[^a-z0-9]+", "-", lowered)
    slug = slug.strip("-")
    return slug[:64]


def _candidate_visibility(user: str) -> list:
    """SQL conditions limiting candidates to this user's (plus legacy shared)."""
    if is_admin(user):
        return []
    return [or_(Candidate.owner_email.is_(None), Candidate.owner_email == norm(user))]


def _org_visibility(user: str) -> list:
    if is_admin(user):
        return []
    return [or_(Organisation.owner_email.is_(None), Organisation.owner_email == norm(user))]


class OrganisationSummary(BaseModel):
    """One org row in the list endpoint, with a candidate count."""

    id: str
    name: str
    logo_color: Optional[str]
    logo_image: Optional[str] = None
    candidate_count: int
    owner_email: Optional[str] = None


class OrganisationDetail(BaseModel):
    """One org + its candidates. Returned by GET /{org_id}."""

    id: str
    name: str
    logo_color: Optional[str]
    logo_image: Optional[str] = None
    candidates: list[dict]


class OrganisationCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    logo_color: Optional[str] = Field(default=None, max_length=7)
    # Optional base64-encoded logo data URL. See _validate_logo_image
    # for the allowed MIME set and size cap.
    logo_image: Optional[str] = Field(
        default=None, max_length=_MAX_LOGO_IMAGE_LEN,
    )
    # Optional explicit slug; if omitted we derive from name.
    id: Optional[str] = Field(default=None, max_length=64)

    @field_validator("logo_color")
    @classmethod
    def validate_hex(cls, v: Optional[str]) -> Optional[str]:
        if v is None or v == "":
            return None
        if not re.match(r"^#[0-9A-Fa-f]{6}$", v):
            raise ValueError(
                "logo_color must be a 6-digit hex code starting with # "
                "(e.g. '#4285F4')"
            )
        return v.upper()

    @field_validator("logo_image")
    @classmethod
    def validate_logo_image(cls, v: Optional[str]) -> Optional[str]:
        return _validate_logo_image(v)


class OrganisationUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    logo_color: Optional[str] = Field(default=None, max_length=7)
    # PATCH semantics: an empty string clears the logo (validator
    # returns None); a missing field leaves it unchanged (the
    # update endpoint checks `payload.logo_image is not None`).
    logo_image: Optional[str] = Field(
        default=None, max_length=_MAX_LOGO_IMAGE_LEN,
    )

    @field_validator("logo_color")
    @classmethod
    def validate_hex(cls, v: Optional[str]) -> Optional[str]:
        if v is None or v == "":
            return None
        if not re.match(r"^#[0-9A-Fa-f]{6}$", v):
            raise ValueError(
                "logo_color must be a 6-digit hex code starting with #"
            )
        return v.upper()

    @field_validator("logo_image")
    @classmethod
    def validate_logo_image(cls, v: Optional[str]) -> Optional[str]:
        return _validate_logo_image(v)


@router.get("")
def list_organisations(
    user: str = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict:
    """List every organisation with its candidate count.

    Single grouped query — avoids the N+1 trap of fetching each org
    then counting candidates per org separately. ORDER BY puts
    'unassigned' last so user-created orgs are visually prominent.
    """
    rows = (
        db.execute(
            select(
                Organisation.id,
                Organisation.name,
                Organisation.logo_color,
                Organisation.logo_image,
                Organisation.owner_email,
                func.count(Candidate.id).label("candidate_count"),
            )
            # Count only candidates this user can see (per-user
            # workspaces, 4 Nov 2026); admins count everything.
            .outerjoin(
                Candidate,
                and_(Candidate.organisation_id == Organisation.id, *_candidate_visibility(user)),
            )
            .where(*_org_visibility(user))
            .group_by(Organisation.id)
            .order_by(
                # Unassigned last, then alphabetical by name.
                (Organisation.id == UNASSIGNED_ORG_ID).desc().nullslast(),
                Organisation.name.asc(),
            )
        )
        .all()
    )
    # `.desc().nullslast()` puts unassigned LAST (True desc = True first;
    # we want True last, so flip — use a CASE expression instead).
    # Re-sort in Python for clarity since we have <= dozens of rows.
    summaries = [
        OrganisationSummary(
            id=r.id,
            name=r.name,
            logo_color=r.logo_color,
            logo_image=r.logo_image,
            candidate_count=r.candidate_count,
            owner_email=r.owner_email,
        ).model_dump()
        for r in rows
        # 3 Nov 2026: every candidate belongs to a real organisation, so
        # the built-in Unassigned row is hidden unless something has
        # landed in it (e.g. candidates moved there when an org was
        # deleted). Keeps the list tidy; the row itself must stay
        # because it's the column default and the delete fallback.
        if not (r.id == UNASSIGNED_ORG_ID and r.candidate_count == 0)
    ]
    summaries.sort(key=lambda o: (o["id"] == UNASSIGNED_ORG_ID, o["name"].lower()))
    return {"organisations": summaries}


@router.post("", status_code=status.HTTP_201_CREATED)
def create_organisation(
    payload: OrganisationCreate,
    user: str = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Create a new organisation."""
    # Resolve slug — explicit > derived.
    if payload.id:
        slug = payload.id.strip().lower()
        if not _SLUG_RE.match(slug):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "id must be lowercase letters/digits/hyphens only "
                    "(e.g. 'google', 'barclays-group')"
                ),
            )
    else:
        slug = _slugify(payload.name)
        if not slug:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "Couldn't derive a URL slug from that name — "
                    "use plain letters/digits in the name, or provide "
                    "an explicit id."
                ),
            )

    existing = db.get(Organisation, slug)
    if existing is not None:
        if payload.id or can_see(existing.owner_email, user):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Organisation {slug!r} already exists.",
            )
        # Someone else's organisation has this slug. Workspaces are
        # private, so suffix rather than reveal it (4 Nov 2026).
        base, n = slug[:60], 2
        while db.get(Organisation, f"{base}-{n}") is not None:
            n += 1
        slug = f"{base}-{n}"

    org = Organisation(
        id=slug,
        name=payload.name.strip(),
        logo_color=payload.logo_color,
        logo_image=payload.logo_image,
        owner_email=norm(user),
    )
    db.add(org)
    db.commit()
    db.refresh(org)
    return {
        "id": org.id,
        "name": org.name,
        "logo_color": org.logo_color,
        "logo_image": org.logo_image,
        "candidate_count": 0,
    }


@router.get("/{org_id}")
def get_organisation(
    org_id: str,
    user: str = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Get one org + its candidates (lightweight projection)."""
    org = visible_organisation(db, org_id, user)
    if org is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown organisation {org_id!r}.",
        )

    candidates = (
        db.execute(
            select(
                Candidate.id,
                Candidate.name,
                Candidate.headline,
                Candidate.archived_at,
                Candidate.updated_at,
                Candidate.owner_email,
            )
            .where(Candidate.organisation_id == org_id, *_candidate_visibility(user))
            .order_by(Candidate.name.asc())
        )
        .all()
    )

    return {
        "id": org.id,
        "name": org.name,
        "logo_color": org.logo_color,
        "logo_image": org.logo_image,
        "owner_email": org.owner_email,
        "candidates": [
            {
                "id": c.id,
                "name": c.name,
                "headline": c.headline,
                "archived_at": (
                    c.archived_at.isoformat() if c.archived_at else None
                ),
                "updated_at": c.updated_at.isoformat() if c.updated_at else None,
                "owner_email": c.owner_email,
            }
            for c in candidates
        ],
    }


@router.patch("/{org_id}")
def update_organisation(
    org_id: str,
    payload: OrganisationUpdate,
    user: str = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Update an org's name and/or logo_color."""
    org = visible_organisation(db, org_id, user)
    if org is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown organisation {org_id!r}.",
        )
    if payload.name is not None:
        org.name = payload.name.strip()
    if payload.logo_color is not None:
        org.logo_color = payload.logo_color or None
    # PATCH semantics for logo_image: explicit field in the payload
    # (even null/empty) updates; absence leaves the existing value
    # alone. The validator already normalised empty string -> None,
    # so writing payload.logo_image directly is correct for the
    # "clear logo" case.
    if "logo_image" in payload.model_fields_set:
        org.logo_image = payload.logo_image
    db.commit()
    db.refresh(org)
    return {
        "id": org.id,
        "name": org.name,
        "logo_color": org.logo_color,
        "logo_image": org.logo_image,
    }


@router.delete("/{org_id}")
def delete_organisation(
    org_id: str,
    user: str = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Delete an org, moving its candidates to 'unassigned'.

    Refuses to delete the 'unassigned' org itself — it's load-
    bearing as the fallback for ON DELETE SET NULL semantics + the
    landing point for unclassified candidates.
    """
    if org_id == UNASSIGNED_ORG_ID:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "The 'unassigned' organisation can't be deleted — "
                "it's where candidates land when their org is "
                "removed."
            ),
        )
    org = visible_organisation(db, org_id, user)
    if org is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown organisation {org_id!r}.",
        )

    # Move candidates to 'unassigned' BEFORE deleting the org row.
    # ON DELETE SET NULL on the FK would NULL the column, but the
    # column is NOT NULL — so we'd get a constraint violation. The
    # explicit reassign is what makes delete safe.
    moved = (
        db.query(Candidate)
        .filter(Candidate.organisation_id == org_id)
        .update({Candidate.organisation_id: UNASSIGNED_ORG_ID})
    )
    db.delete(org)
    db.commit()
    return {
        "deleted": True,
        "id": org_id,
        "candidates_reassigned": moved,
    }
