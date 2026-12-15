"""Per-researcher workspaces (4 Nov 2026).

Jane Doe and John Doe each see only their own organisations and
candidates. Admins see everything, labelled by owner. Legacy rows with
no owner stay visible to all until assign_owner.py runs.
"""

from __future__ import annotations

import pytest
from app.core.auth import make_session_token
from app.db.models import Candidate, Organisation
from app.db.seed import seed_robin
from app.main import app
from app.scripts import assign_owner
from fastapi.testclient import TestClient

JANE = "jane.doe@trustees-unlimited.co.uk"
JOHN = "john.doe@trustees-unlimited.co.uk"
ADMIN = "admin@example.com"


def _as(email: str) -> TestClient:
    c = TestClient(app)
    c.cookies.set("tm_session", make_session_token(email))
    return c


def _payload(name: str, org: str) -> dict:
    return {
        "name": name,
        "headline": "Finance director.",
        "organisation_id": org,
        "facts": [{"label": "Causes", "value": "education"}],
        "sections": [],
        "filter_name_keywords": ["education"],
        "filter_geo_keywords": ["london"],
        "primary_cause_keywords": ["education"],
    }


@pytest.fixture
def two_workspaces(db_session):
    if db_session.get(Organisation, "unassigned") is None:
        db_session.add(Organisation(id="unassigned", name="Unassigned"))
        db_session.commit()
    jane, john = _as(JANE), _as(JOHN)
    assert jane.post("/api/organisations", json={"name": "Acme"}).status_code == 201
    r = jane.post("/api/candidates", json=_payload("Alex Smith", "acme"))
    assert r.status_code == 201, r.text
    return jane, john


def test_each_sees_only_their_own(two_workspaces):
    jane, john = two_workspaces
    assert [o["id"] for o in jane.get("/api/organisations").json()["organisations"]] == ["acme"]
    assert [c["id"] for c in jane.get("/api/candidates").json()["candidates"]] == ["alex-smith"]
    assert john.get("/api/organisations").json()["organisations"] == []
    assert john.get("/api/candidates").json()["candidates"] == []


@pytest.mark.parametrize("path", [
    "/api/candidates/alex-smith",
    "/api/candidates/alex-smith/matches?type=advertised",
    "/api/candidates/alex-smith/feedback",
    "/api/candidates/alex-smith/shortlist",
    "/api/candidates/alex-smith/match-runs/advertised/status",
    "/api/candidates/alex-smith/cache-stats",
    "/api/organisations/acme",
])
def test_other_researchers_items_read_as_missing(two_workspaces, path):
    _, john = two_workspaces
    assert john.get(path).status_code == 404


def test_cannot_change_someone_elses(two_workspaces):
    _, john = two_workspaces
    assert john.post("/api/candidates/alex-smith/archive").status_code == 404
    assert john.patch("/api/organisations/acme", json={"name": "Hijacked"}).status_code == 404
    assert john.delete("/api/organisations/acme").status_code == 404
    assert john.put("/api/candidates/alex-smith/shortlist", json={
        "match_key": "k", "match_type": "advertised", "title": "T"}).status_code == 404


def test_same_names_dont_clash_or_leak(two_workspaces):
    _, john = two_workspaces
    r = john.post("/api/organisations", json={"name": "Acme"})
    assert r.status_code == 201 and r.json()["id"] == "acme-2"
    r = john.post("/api/candidates", json=_payload("Alex Smith", "acme-2"))
    assert r.status_code == 201 and r.json()["id"] == "alex-smith-2"
    assert [c["id"] for c in john.get("/api/candidates").json()["candidates"]] == ["alex-smith-2"]


def test_cannot_file_candidate_under_someone_elses_org(two_workspaces, db_session):
    _, john = two_workspaces
    r = john.post("/api/candidates", json=_payload("Sam Lee", "acme"))
    assert r.status_code == 201
    db_session.expire_all()
    assert db_session.get(Candidate, r.json()["id"]).organisation_id == "unassigned"


def test_admin_sees_everyone_with_owner(two_workspaces):
    jane, john = two_workspaces
    john.post("/api/organisations", json={"name": "Beta"})
    admin = _as(ADMIN)
    orgs = {o["id"]: o["owner_email"] for o in admin.get("/api/organisations").json()["organisations"]}
    assert orgs == {"acme": JANE, "beta": JOHN}
    cands = admin.get("/api/candidates").json()["candidates"]
    assert [(c["id"], c["owner_email"]) for c in cands] == [("alex-smith", JANE)]
    assert admin.get("/api/candidates/alex-smith").json()["owner_email"] == JANE


def test_legacy_rows_shared_until_assigned(db_session):
    seed_robin(db_session)  # no owner: legacy shared row
    assert _as(JOHN).get("/api/candidates/robin").status_code == 200
    out = assign_owner.run(db_session, "Jane.Doe@trustees-unlimited.co.uk", confirm=False)
    assert out["candidates"] == ["Robin"] and db_session.get(Candidate, "robin").owner_email is None
    assign_owner.run(db_session, JANE, confirm=True)
    assert db_session.get(Candidate, "robin").owner_email == JANE
    assert _as(JOHN).get("/api/candidates/robin").status_code == 404
    assert _as(JANE).get("/api/candidates/robin").status_code == 200


def test_costs_are_per_researcher(two_workspaces, monkeypatch):
    jane, john = two_workspaces
    _as(ADMIN).get("/api/admin/cost/summary")  # puts the matcher dir on sys.path
    import cost_tracker

    rows = [
        {"timestamp": "2026-11-04T10:00:00", "operation": "x", "model": "m", "cost_usd": "1.0", "candidate_id": "alex-smith"},
        {"timestamp": "2026-11-04T10:00:00", "operation": "x", "model": "m", "cost_usd": "2.0", "candidate_id": "someone-else"},
        {"timestamp": "2026-11-04T10:00:00", "operation": "x", "model": "m", "cost_usd": "4.0", "candidate_id": ""},
    ]
    monkeypatch.setattr(cost_tracker, "_read_rows", lambda path=None: rows)
    assert jane.get("/api/admin/cost/summary").json()["all_time"]["usd"] == 1.0
    assert john.get("/api/admin/cost/summary").json()["all_time"]["usd"] == 0.0
    admin = _as(ADMIN).get("/api/admin/cost/summary").json()
    assert admin["all_time"]["usd"] == 7.0
    assert admin["by_owner"]["all_time"][JANE]["usd"] == 1.0
    assert admin["by_owner"]["all_time"]["unattributed"]["usd"] == 6.0


def test_cost_log_gains_candidate_column_without_losing_rows(tmp_path, monkeypatch):
    import csv

    import claude_evaluator as ce

    log = tmp_path / "api_cost_log.csv"
    old_fields = ce.API_COST_LOG_FIELDS[:-1]
    with log.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=old_fields)
        w.writeheader()
        w.writerow({f: "0" for f in old_fields} | {"timestamp": "2026-11-01T09:00:00", "cost_usd": "0.5"})
    monkeypatch.setattr(ce, "API_COST_LOG", log)
    monkeypatch.setenv(ce.COST_CANDIDATE_ENV, "alex-smith")
    ce._log_api_call(operation="t", charity_name="c", model="claude-sonnet-5-5", input_tokens=10, output_tokens=10)
    rows = list(csv.DictReader(log.open(encoding="utf-8")))
    assert len(rows) == 2
    assert rows[0]["candidate_id"] == "" and rows[0]["cost_usd"] == "0.5"
    assert rows[1]["candidate_id"] == "alex-smith"
