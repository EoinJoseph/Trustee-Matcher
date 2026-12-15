"""Full reset script and the shared candidate delete (3 Nov 2026)."""

from __future__ import annotations

import json

from app.core.auth import make_session_token
from app.db.models import (
    Candidate,
    DoNotSeed,
    GeneralFeedback,
    Match,
    MatchFeedback,
    MatchRun,
    Organisation,
    ShortlistItem,
)
from app.db.seed import seed_all, seed_casey, seed_robin
from app.main import app
from app.scripts import reset_all
from fastapi.testclient import TestClient

ADMIN_EMAIL = "admin@example.com"


def _populate(db) -> None:
    seed_robin(db)
    seed_casey(db)
    if db.get(Organisation, "unassigned") is None:
        db.add(Organisation(id="unassigned", name="Unassigned"))
    db.add(Organisation(id="acme", name="Acme Search"))
    db.flush()
    db.get(Candidate, "robin").organisation_id = "acme"
    run = MatchRun(candidate_id="robin", mode="advertised")
    db.add(run)
    db.flush()
    db.add(Match(candidate_id="robin", match_type="advertised", match_key="k1",
                 charity_name="Test", payload_json={}, match_run_id=run.id))
    db.add(MatchFeedback(user_email=ADMIN_EMAIL, candidate_id="robin",
                         charity_number="k1", match_type="advertised", rating="down"))
    db.add(ShortlistItem(candidate_id="robin", match_key="k1", match_type="advertised",
                         title="Trustee", added_by=ADMIN_EMAIL))
    db.add(GeneralFeedback(user_email=ADMIN_EMAIL, text="a note", candidate_id="robin"))
    db.commit()


def test_dry_run_deletes_nothing(db_session, tmp_path):
    _populate(db_session)
    out = reset_all.run(db_session, confirm=False, out_dir=tmp_path)
    assert out["plan"]["candidates"] == 2
    assert out["plan"]["organisations"] == 1
    assert out["plan"]["shortlist_items"] == 1
    assert db_session.query(Candidate).count() == 2
    assert not list(tmp_path.iterdir())


def test_confirm_backs_up_then_wipes_everything(db_session, tmp_path):
    _populate(db_session)
    out = reset_all.run(db_session, confirm=True, out_dir=tmp_path)

    backup = json.loads((tmp_path / out["backup"].split("/")[-1]).read_text())
    assert {c["id"] for c in backup["candidates"]} == {"robin", "casey"}
    assert [o["id"] for o in backup["organisations"]] == ["acme"]
    assert len(backup["shortlist_items"]) == 1

    db_session.expire_all()
    assert db_session.query(Candidate).count() == 0
    assert db_session.query(Match).count() == 0
    assert db_session.query(MatchRun).count() == 0
    assert db_session.query(MatchFeedback).count() == 0
    assert db_session.query(ShortlistItem).count() == 0
    assert [o.id for o in db_session.query(Organisation).all()] == ["unassigned"]
    # General notes survive with the candidate link cleared.
    note = db_session.query(GeneralFeedback).one()
    assert note.text == "a note"
    # Built-in seeds are tombstoned, so a restart doesn't bring them back.
    assert db_session.get(DoNotSeed, "robin") is not None
    assert db_session.get(DoNotSeed, "casey") is not None
    seed_all(db_session)
    assert db_session.query(Candidate).count() == 0


def test_delete_endpoint_clears_shortlist(db_session):
    seed_robin(db_session)
    db_session.add(ShortlistItem(candidate_id="robin", match_key="k1", match_type="advertised",
                                 title="Trustee", added_by=ADMIN_EMAIL))
    db_session.commit()
    client = TestClient(app)
    client.cookies.set("tm_session", make_session_token(ADMIN_EMAIL))
    client.post("/api/candidates/robin/archive")
    r = client.delete("/api/candidates/robin")
    assert r.status_code == 200
    assert r.json()["cascaded"]["shortlist_items"] == 1
    db_session.expire_all()
    assert db_session.query(ShortlistItem).count() == 0
