"""
Per-researcher workspaces (4 Nov 2026).

Each researcher sees only the organisations and candidates they own.
Admins (settings.admin_emails) see everything, labelled by owner.

Rows with `owner_email IS NULL` are legacy shared rows from before
ownership existed: everyone can see them until
`backend/app/scripts/assign_owner.py` gives them an owner. The built-in
"unassigned" organisation always stays NULL, but its candidates are
still filtered by their own owner.

Invisible items behave exactly like missing ones (404), so a researcher
can't learn that someone else's candidate exists.
"""

from __future__ import annotations

from typing import Optional

from sqlalchemy import or_
from sqlalchemy.orm import Query, Session

from app.core.deps import _admin_email_set
from app.db.models import Candidate, Organisation


def norm(email: Optional[str]) -> str:
    return (email or "").strip().lower()


def is_admin(user: str) -> bool:
    return norm(user) in _admin_email_set()


def can_see(owner_email: Optional[str], user: str) -> bool:
    return owner_email is None or norm(owner_email) == norm(user) or is_admin(user)


def filter_candidates(query: Query, user: str) -> Query:
    if is_admin(user):
        return query
    return query.filter(or_(Candidate.owner_email.is_(None), Candidate.owner_email == norm(user)))


def filter_organisations(query: Query, user: str) -> Query:
    if is_admin(user):
        return query
    return query.filter(or_(Organisation.owner_email.is_(None), Organisation.owner_email == norm(user)))


def visible_candidate(db: Session, candidate_id: str, user: str) -> Optional[Candidate]:
    """The candidate, or None if it doesn't exist OR belongs to someone else."""
    c = db.get(Candidate, candidate_id)
    return c if c is not None and can_see(c.owner_email, user) else None


def visible_organisation(db: Session, org_id: str, user: str) -> Optional[Organisation]:
    o = db.get(Organisation, org_id)
    return o if o is not None and can_see(o.owner_email, user) else None
