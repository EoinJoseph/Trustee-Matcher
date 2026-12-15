"""Unassigned stays hidden when empty; candidate list carries org + updated time (3 Nov 2026)."""

from __future__ import annotations

from app.core.auth import make_session_token
from app.db.models import Candidate, Organisation
from app.db.seed import seed_robin
from app.main import app
from fastapi.testclient import TestClient


def _client() -> TestClient:
    c = TestClient(app)
    c.cookies.set("tm_session", make_session_token("jane.doe@trustees-unlimited.co.uk"))
    return c


def _ensure_unassigned(db) -> None:
    if db.get(Organisation, "unassigned") is None:
        db.add(Organisation(id="unassigned", name="Unassigned"))
        db.commit()


def test_empty_unassigned_is_hidden(db_session):
    _ensure_unassigned(db_session)
    db_session.add(Organisation(id="acme", name="Acme"))
    db_session.commit()
    ids = [o["id"] for o in _client().get("/api/organisations").json()["organisations"]]
    assert ids == ["acme"]


def test_unassigned_shows_when_it_has_candidates(db_session):
    _ensure_unassigned(db_session)
    seed_robin(db_session)
    db_session.get(Candidate, "robin").organisation_id = "unassigned"
    db_session.commit()
    ids = [o["id"] for o in _client().get("/api/organisations").json()["organisations"]]
    assert "unassigned" in ids


def test_candidate_list_has_org_and_updated(db_session):
    _ensure_unassigned(db_session)
    seed_robin(db_session)
    row = _client().get("/api/candidates").json()["candidates"][0]
    assert row["organisation_id"]
    assert row["updated_at"]
