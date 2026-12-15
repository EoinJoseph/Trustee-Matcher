"""Shortlist endpoints (redesign, 3 Nov 2026)."""

from __future__ import annotations

from app.core.auth import make_session_token
from app.db.seed import seed_robin
from app.main import app
from fastapi.testclient import TestClient

ALLOWED = "jane.doe@trustees-unlimited.co.uk"
URL = "/api/candidates/robin/shortlist"
ITEM = {
    "match_key": "https://example.org/role/1",
    "match_type": "advertised",
    "title": "Trustee",
    "organisation": "The Cyber Trust",
    "url": "https://example.org/role/1",
    "score": 9,
    "closing_date": "12 Dec 2026",
}


def _client() -> TestClient:
    c = TestClient(app)
    c.cookies.set("tm_session", make_session_token(ALLOWED))
    return c


def test_requires_sign_in(db_session):  # noqa: ARG001
    assert TestClient(app).get(URL).status_code == 401


def test_add_list_update_remove(db_session):
    seed_robin(db_session)
    c = _client()
    assert c.get(URL).json() == []

    r = c.put(URL, json=ITEM)
    assert r.status_code == 200
    assert r.json()["added_by"] == ALLOWED

    # Re-adding updates instead of duplicating.
    c.put(URL, json={**ITEM, "score": 8})
    items = c.get(URL).json()
    assert len(items) == 1 and items[0]["score"] == 8

    r = c.delete(URL, params={"match_key": ITEM["match_key"], "match_type": "advertised"})
    assert r.status_code == 204
    assert c.get(URL).json() == []


def test_rejects_bad_type_and_unknown_candidate(db_session):
    seed_robin(db_session)
    c = _client()
    assert c.put(URL, json={**ITEM, "match_type": "other"}).status_code == 422
    assert c.get("/api/candidates/nobody/shortlist").status_code == 404
