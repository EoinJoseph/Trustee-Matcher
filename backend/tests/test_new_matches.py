"""New close matches are flagged after a daily re-score (27 Nov 2026)."""

from datetime import datetime, timedelta, timezone

from app.core import new_matches
from app.db.matches_persistence import replace_matches_for_run, start_match_run
from app.db.models import Candidate, Match


def _row(url, score, title="Trustee"):
    return {"role_url": url, "role_title": title, "charity_name": "Charity " + url[-1], "match_score": str(score)}


def _run(db, rows):
    run = start_match_run(db, "nina", "advertised")
    replace_matches_for_run(db, "nina", "advertised", rows, match_run_id=run.id)
    db.commit()


def test_new_close_role_is_flagged_and_first_run_is_not(db_session):
    db = db_session
    db.add(Candidate(id="nina", name="Nina", headline="", facts_json=[], sections_json=[],
                     matches_csv_path="x", advertised_matches_csv_path="y", organisation_id="unassigned",
                     last_opened_at=datetime.now(timezone.utc) - timedelta(days=1)))
    db.commit()

    _run(db, [_row("https://a/1", 9), _row("https://a/2", 6)])
    assert new_matches.for_candidates(db, [db.get(Candidate, "nina")]) == {}  # first run: nothing "new"

    _run(db, [_row("https://a/1", 9), _row("https://a/2", 6), _row("https://a/3", 8, "Chair"), _row("https://a/4", 7)])
    fresh = new_matches.for_candidates(db, [db.get(Candidate, "nina")])["nina"]
    assert [r["role_title"] for r in fresh] == ["Chair"]  # 7/10 is new but not close

    # The old role keeps its first-seen time across the replace.
    m1 = db.query(Match).filter_by(match_key="https://a/1").one()
    assert m1.payload_json["_new_role"] is False

    # Opening the candidate clears the Home notice.
    c = db.get(Candidate, "nina")
    c.last_opened_at = datetime.now(timezone.utc) + timedelta(seconds=1)
    db.commit()
    assert new_matches.for_candidates(db, [c]) == {}
