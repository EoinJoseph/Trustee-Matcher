"""Idle candidates: paused after 7 days, auto-archived after 14 (27 Nov 2026)."""

from datetime import datetime, timedelta, timezone

from app.core import activity
from app.db.models import Candidate


def _cand(db, cid, days_ago, owner="jane@example.org", archived=False):
    now = datetime.now(timezone.utc)
    c = Candidate(
        id=cid, name=cid.title(), headline="", facts_json=[], sections_json=[],
        matches_csv_path=f"outputs/{cid}_matches.csv", organisation_id="unassigned",
        owner_email=owner, last_opened_at=now - timedelta(days=days_ago),
        archived_at=now if archived else None,
    )
    db.add(c)
    db.commit()
    return c


def test_pause_and_archive_rules(db_session):
    fresh = _cand(db_session, "fresh", 2)
    idle = _cand(db_session, "idle", 8)
    stale = _cand(db_session, "stale", 15)
    _cand(db_session, "gone", 1, archived=True)

    assert not activity.is_paused(fresh)
    assert activity.is_paused(idle)
    assert activity.summary(idle)["days_until_archive"] == 6

    assert activity.refresh_candidate_ids(db_session) == ["fresh"]

    assert activity.auto_archive_idle(db_session) == ["stale"]
    db_session.refresh(stale)
    assert stale.archived_at is not None and stale.archived_reason == activity.INACTIVE
    db_session.refresh(idle)
    assert idle.archived_at is None


def test_only_owner_opens_count(db_session):
    c = _cand(db_session, "owned", 9)
    assert activity.counts_as_activity(c, "JANE@example.org")
    assert not activity.counts_as_activity(c, "admin@example.org")
    c.owner_email = None
    assert activity.counts_as_activity(c, "anyone@example.org")


def test_mark_active_keeps_updated_at(db_session):
    c = _cand(db_session, "keep", 9)
    before = c.updated_at
    activity.mark_active(db_session, c)
    db_session.expire_all()
    c2 = db_session.get(Candidate, "keep")
    assert not activity.is_paused(c2)
    assert c2.updated_at.replace(tzinfo=None) == before.replace(tzinfo=None)


def test_opening_the_page_counts_and_catches_up(db_session, monkeypatch):
    from app.api import candidates as api
    from app.core.auth import make_session_token
    from app.main import app
    from fastapi.testclient import TestClient

    from tests.test_candidates import ALLOWED

    calls = []
    monkeypatch.setattr(api, "trigger_match_run", lambda cid, *a, **k: calls.append(cid))
    _cand(db_session, "sleepy", 9, owner=ALLOWED)
    client = TestClient(app)
    client.cookies.set("tm_session", make_session_token(ALLOWED))

    # The brief panel's plain fetch doesn't count as opening.
    r = client.get("/api/candidates/sleepy")
    assert r.json()["paused"] is True and r.json()["was_paused"] is False and calls == []

    r = client.get("/api/candidates/sleepy?track=true").json()
    assert r["was_paused"] is True and r["paused"] is False
    assert r["days_until_archive"] == activity.archive_days()
    assert calls == ["sleepy"]
