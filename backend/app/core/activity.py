"""
Candidate activity: pause and auto-archive idle candidates (27 Nov 2026).

Why: the daily refresh re-scores every active candidate against new
recruiter-website roles, and that scoring is the only daily AI spend.
Candidates nobody is working on were costing money every morning.

Rules (env overridable):
- Opening, creating, editing or restoring a candidate counts as activity
  (only the owner's opens count; an admin browsing doesn't keep someone
  else's candidate alive).
- Not opened for CANDIDATE_PAUSE_DAYS (7): the daily refresh skips them.
  Opening them again catches up straight away.
- Not opened for CANDIDATE_ARCHIVE_DAYS (14): auto-archived at the
  daily refresh, with archived_reason "inactive". Restoring brings
  them back.
"""

from __future__ import annotations

import math
import os
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy.orm import Session

INACTIVE = "inactive"


def _days(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, default)))
    except ValueError:
        return default


def pause_days() -> int:
    return _days("CANDIDATE_PAUSE_DAYS", 7)


def archive_days() -> int:
    return max(pause_days() + 1, _days("CANDIDATE_ARCHIVE_DAYS", 14))


def _aware(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def last_active(candidate) -> datetime:
    """When the candidate was last worked on (opened, created, edited)."""
    return _aware(candidate.last_opened_at) or _aware(candidate.created_at) or datetime.now(timezone.utc)


def idle_days(candidate, now: Optional[datetime] = None) -> float:
    now = now or datetime.now(timezone.utc)
    return (now - last_active(candidate)).total_seconds() / 86400


def is_paused(candidate, now: Optional[datetime] = None) -> bool:
    return candidate.archived_at is None and idle_days(candidate, now) >= pause_days()


def summary(candidate, now: Optional[datetime] = None) -> dict:
    """What the frontend needs to explain the rules for one candidate."""
    now = now or datetime.now(timezone.utc)
    idle = idle_days(candidate, now)
    return {
        "last_opened_at": last_active(candidate).isoformat(),
        "archived_reason": candidate.archived_reason,
        "paused": is_paused(candidate, now),
        "pause_days": pause_days(),
        "archive_days": archive_days(),
        # Whole days left before auto-archive (0 = archived at the next refresh).
        "days_until_archive": max(0, math.ceil(archive_days() - idle)) if candidate.archived_at is None else None,
    }


def counts_as_activity(candidate, user: str) -> bool:
    """Only the owner's activity counts (or anyone's on a legacy shared row)."""
    owner = (candidate.owner_email or "").lower()
    return not owner or owner == (user or "").lower()


def mark_active(db: Session, candidate, now: Optional[datetime] = None) -> None:
    """Record activity without touching updated_at (the dashboard sorts on it)."""
    from app.db.models import Candidate

    now = now or datetime.now(timezone.utc)
    values = {Candidate.last_opened_at: now, Candidate.updated_at: Candidate.updated_at}
    last = _aware(candidate.last_opened_at)
    # A reload within half an hour is the same visit: keep the "new since
    # your last visit" badges until the researcher has really moved on.
    if last is None or now - last > timedelta(minutes=30):
        values[Candidate.prev_opened_at] = last
    db.query(Candidate).filter(Candidate.id == candidate.id).update(values, synchronize_session=False)
    db.commit()
    # Mirror onto the loaded object without marking it dirty (a dirty
    # object would bump updated_at on the next commit).
    from sqlalchemy.orm.attributes import set_committed_value

    set_committed_value(candidate, "last_opened_at", now)
    if Candidate.prev_opened_at in values:
        set_committed_value(candidate, "prev_opened_at", last)


def refresh_candidate_ids(db: Session, now: Optional[datetime] = None) -> list[str]:
    """Active candidates the daily refresh should re-score: not archived,
    opened within the pause window."""
    from app.db.models import Candidate

    now = now or datetime.now(timezone.utc)
    rows = db.query(Candidate).filter(Candidate.archived_at.is_(None)).order_by(Candidate.id).all()
    return [c.id for c in rows if not is_paused(c, now)]


def auto_archive_idle(db: Session, now: Optional[datetime] = None) -> list[str]:
    """Archive active candidates nobody has opened for archive_days().
    Returns their ids."""
    from app.db.models import Candidate

    now = now or datetime.now(timezone.utc)
    done = []
    for c in db.query(Candidate).filter(Candidate.archived_at.is_(None)).all():
        if idle_days(c, now) >= archive_days():
            c.archived_at = now
            c.archived_reason = INACTIVE
            done.append(c.id)
    if done:
        db.commit()
    return done
