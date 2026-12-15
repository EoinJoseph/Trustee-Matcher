"""
Tests for /api/candidates/{candidate_id}/matches.

Three layers:
- Auth gate: protected endpoints must 401 without a session cookie.
- Candidate gate: endpoint 404s for unknown candidates (vs the
  separate 404 for "candidate exists, no matches in DB").
- Filter behaviour: status / has_evidence query params narrow results
  correctly. Filters use a tiny synthetic dataset (no dependency on
  the real outputs/robin_matches.csv) so tests run hermetic.

M1.1 phase 5 (5 May 2026): the source of truth moved from CSV files
to the `matches` table. These tests seed `Match` rows directly via
`_seed_matches()` rather than patching a CSV-loader. The helper
mirrors the previous `_fake_rows()` / `_fake_advertised_rows()`
contracts so the surface area for test edits stayed minimal.
"""

import pytest
from app.core.auth import make_session_token
from app.db.models import Match
from app.db.seed import seed_robin
from app.main import app
from fastapi.testclient import TestClient

ALLOWED = "researcher@trustees-unlimited.co.uk"


def _signed_in_client() -> TestClient:
    client = TestClient(app)
    client.cookies.set("tm_session", make_session_token(ALLOWED))
    return client


def _fake_rows() -> list[dict]:
    """Tiny in-memory fixture matching the unadvertised matches CSV
    schema. `registered_charity_number` is required as the natural
    identity field for the Match.match_key column.
    """
    return [
        {
            "charity_name": "Open Music Charity",
            "registered_charity_number": "1000001",
            "has_evidence": "True",
            "closing_status": "open",
            "match_score": "8",
            "evidence_quote": "We are looking for trustees",
        },
        {
            "charity_name": "Expired Theatre Trust",
            "registered_charity_number": "1000002",
            "has_evidence": "True",
            "closing_status": "expired",
            "match_score": "6",
            "evidence_quote": "Closing date 1 January 2020",
        },
        {
            "charity_name": "Rolling Choir",
            "registered_charity_number": "1000003",
            "has_evidence": "True",
            "closing_status": "no date",
            "match_score": "5",
            "evidence_quote": "We always welcome new trustees",
        },
        {
            "charity_name": "No Evidence Org",
            "registered_charity_number": "1000004",
            "has_evidence": "False",
            "closing_status": "no date",
            "match_score": "0",
            "reason_no_evidence": "Mission unrelated",
        },
    ]


def _seed_matches(
    db_session,
    candidate_id: str,
    match_type: str,
    rows: list[dict],
) -> None:
    """Persist a list of CSV-shape row dicts as `Match` rows.

    Replaces the M1.0 / M1.1-phase-4 pattern of patching
    `_load_matches` to inject test data — the matches API now reads
    from the DB, so tests put rows there. Mirrors the
    `_ingest_csv_rows` helper in `app.db.matches_backfill` but is
    kept inline so test failures stay debuggable without crossing
    module boundaries.
    """
    for row in rows:
        if match_type == "unadvertised":
            key = row["registered_charity_number"]
        else:
            key = row["role_url"]

        score = row.get("match_score")
        if score not in (None, ""):
            try:
                score_int = int(float(score))
            except (TypeError, ValueError):
                score_int = None
        else:
            score_int = None

        has_ev_raw = (row.get("has_evidence") or "").lower()
        if has_ev_raw == "true":
            has_evidence = True
        elif has_ev_raw == "false":
            has_evidence = False
        else:
            has_evidence = None

        db_session.add(Match(
            candidate_id=candidate_id,
            match_type=match_type,
            match_key=key,
            charity_name=row.get("charity_name") or row.get("role_title") or "(unknown)",
            match_score=score_int,
            has_evidence=has_evidence,
            closing_status=(row.get("closing_status") or "") or None,
            payload_json=dict(row),
        ))
    db_session.commit()


@pytest.fixture()
def signed_in_with_robin(db_session):
    """The common setup for matches tests: a clean DB with Robin
    seeded, plus an authenticated TestClient.
    """
    seed_robin(db_session)
    return _signed_in_client()


class TestAuthGate:
    def test_returns_401_without_cookie(self, db_session):  # noqa: ARG002
        fresh = TestClient(app)
        response = fresh.get("/api/candidates/robin/matches")
        assert response.status_code == 401

    def test_returns_401_with_garbage_cookie(self, db_session):  # noqa: ARG002
        fresh = TestClient(app)
        fresh.cookies.set("tm_session", "garbage-token")
        response = fresh.get("/api/candidates/robin/matches")
        assert response.status_code == 401


class TestCandidateGate:
    def test_unknown_candidate_returns_404(self, db_session):
        seed_robin(db_session)  # only robin exists
        client = _signed_in_client()
        response = client.get("/api/candidates/jane/matches")
        assert response.status_code == 404
        assert "Unknown candidate" in response.json()["detail"]


class TestListMatches:
    def test_returns_404_when_no_db_rows_or_csv(
        self, signed_in_with_robin, db_session,
    ):
        # Candidate exists, but no DB rows AND the seeded CSV path
        # doesn't exist on disk → backfill ingests nothing → 404.
        # (Robin's seed default points at outputs/robin_matches.csv;
        # for hermetic tests we'd rather not rely on that file existing.)
        from app.db.models import Candidate
        candidate = db_session.get(Candidate, "robin")
        candidate.matches_csv_path = "outputs/_does_not_exist.csv"
        db_session.commit()

        response = signed_in_with_robin.get("/api/candidates/robin/matches")
        assert response.status_code == 404
        assert "No matches in DB" in response.json()["detail"]

    def test_returns_200_with_empty_list_when_matcher_ran_with_zero_results(
        self, signed_in_with_robin, db_session,
    ):
        # Task #114 — distinguish "matcher never ran" from "matcher
        # ran and found nothing". The endpoint used to 404 on both,
        # which made a successful-but-empty run look identical to a
        # fresh candidate, bouncing researchers to the "Run
        # unadvertised match" CTA. Now: 200 with `matches: []` + a
        # `last_scored_at` timestamp so the frontend can render the
        # distinct empty state.
        from datetime import datetime, timezone

        from app.db.models import Candidate, MatchRun
        candidate = db_session.get(Candidate, "robin")
        candidate.matches_csv_path = "outputs/_also_does_not_exist.csv"
        db_session.commit()

        completed_at = datetime(2026, 5, 19, 18, 0, 0, tzinfo=timezone.utc)
        db_session.add(MatchRun(
            candidate_id="robin",
            mode="unadvertised",
            started_at=completed_at,
            completed_at=completed_at,
            total_matched=0,
        ))
        db_session.commit()

        response = signed_in_with_robin.get(
            "/api/candidates/robin/matches",
        )
        assert response.status_code == 200
        body = response.json()
        assert body["matches"] == []
        assert body["summary"]["total"] == 0
        assert body["summary"]["evidence"] == 0
        assert body["summary"]["no_evidence"] == 0
        # last_scored_at is the signal the frontend uses to render
        # the "0 results" empty state rather than the "never run" CTA.
        assert body["summary"]["last_scored_at"] is not None

    def test_advertised_returns_200_with_empty_list_when_ran_with_zero_results(
        self, signed_in_with_robin, db_session,
    ):
        # Same as the unadvertised case but for advertised. Brendan's
        # "equestrian cahrity" run on 19 May 2026 produced 360 results
        # but all <60% — different exact failure mode but the same
        # underlying class of "ran successfully, empty result" that
        # the UI needs to distinguish from "never ran".
        from datetime import datetime, timezone

        from app.db.models import Candidate, MatchRun
        candidate = db_session.get(Candidate, "robin")
        candidate.advertised_matches_csv_path = (
            "outputs/_also_does_not_exist_adv.csv"
        )
        db_session.commit()

        completed_at = datetime(2026, 5, 19, 18, 30, 0, tzinfo=timezone.utc)
        db_session.add(MatchRun(
            candidate_id="robin",
            mode="advertised",
            started_at=completed_at,
            completed_at=completed_at,
            total_matched=0,
        ))
        db_session.commit()

        response = signed_in_with_robin.get(
            "/api/candidates/robin/matches?type=advertised",
        )
        assert response.status_code == 200
        body = response.json()
        assert body["type"] == "advertised"
        assert body["matches"] == []
        assert body["summary"]["total"] == 0
        assert body["summary"]["last_scored_at"] is not None

    def test_returns_full_list_when_no_filter(
        self, signed_in_with_robin, db_session,
    ):
        _seed_matches(db_session, "robin", "unadvertised", _fake_rows())
        response = signed_in_with_robin.get("/api/candidates/robin/matches")
        assert response.status_code == 200
        body = response.json()
        assert body["candidate"] == "robin"
        assert body["user"] == ALLOWED.lower()
        assert body["summary"]["total"] == 4
        assert body["summary"]["evidence"] == 3
        assert body["summary"]["no_evidence"] == 1
        # last_updated key is always present for stable frontend typing.
        # Value is None here because Robin's seeded CSV path doesn't
        # exist on disk in the test sandbox.
        assert "last_updated" in body["summary"]
        assert len(body["matches"]) == 4

    def test_last_updated_is_iso_when_csv_present(
        self, db_session, tmp_path,
    ):
        # The CSV mtime still backs `last_updated` until the matcher's
        # writer side migrates. Drop a real file via tmp_path, point a
        # candidate at it, seed one matching DB row, and verify the
        # timestamp round-trips as ISO 8601.
        from app.db.models import Candidate

        fake_csv = tmp_path / "fake.csv"
        fake_csv.write_text(
            "charity_name,registered_charity_number,has_evidence\n"
            "Foo,1234567,True\n",
        )

        c = Candidate(
            id="robin",
            name="Robin",
            headline="x",
            facts_json=[],
            sections_json=[],
            matches_csv_path=str(fake_csv),
        )
        db_session.add(c)
        db_session.commit()

        # Don't seed Match rows — let the on-demand backfill ingest the
        # CSV row itself. That exercises the full request → backfill →
        # DB read path.
        client = _signed_in_client()
        response = client.get("/api/candidates/robin/matches")
        assert response.status_code == 200
        last = response.json()["summary"]["last_updated"]
        assert last is not None
        from datetime import datetime
        datetime.fromisoformat(last)  # raises if not a valid ISO 8601 string

    def test_filter_by_status_open(
        self, signed_in_with_robin, db_session,
    ):
        _seed_matches(db_session, "robin", "unadvertised", _fake_rows())
        response = signed_in_with_robin.get(
            "/api/candidates/robin/matches?status=open",
        )
        assert response.status_code == 200
        body = response.json()
        # Summary is always for the full dataset, not the filter.
        assert body["summary"]["total"] == 4
        assert len(body["matches"]) == 1
        assert body["matches"][0]["charity_name"] == "Open Music Charity"

    def test_filter_by_status_expired(
        self, signed_in_with_robin, db_session,
    ):
        _seed_matches(db_session, "robin", "unadvertised", _fake_rows())
        response = signed_in_with_robin.get(
            "/api/candidates/robin/matches?status=expired",
        )
        assert response.status_code == 200
        body = response.json()
        assert len(body["matches"]) == 1
        assert body["matches"][0]["charity_name"] == "Expired Theatre Trust"

    def test_filter_by_has_evidence_true(
        self, signed_in_with_robin, db_session,
    ):
        _seed_matches(db_session, "robin", "unadvertised", _fake_rows())
        response = signed_in_with_robin.get(
            "/api/candidates/robin/matches?has_evidence=true",
        )
        assert response.status_code == 200
        body = response.json()
        # Summary is unchanged by the filter — describes the full dataset.
        assert body["summary"]["total"] == 4
        assert body["summary"]["evidence"] == 3
        assert body["summary"]["no_evidence"] == 1
        # Matches array is filtered.
        assert len(body["matches"]) == 3
        names = [r["charity_name"] for r in body["matches"]]
        assert "No Evidence Org" not in names

    def test_filter_by_has_evidence_false(
        self, signed_in_with_robin, db_session,
    ):
        _seed_matches(db_session, "robin", "unadvertised", _fake_rows())
        response = signed_in_with_robin.get(
            "/api/candidates/robin/matches?has_evidence=false",
        )
        assert response.status_code == 200
        body = response.json()
        assert body["summary"]["total"] == 4
        assert len(body["matches"]) == 1
        assert body["matches"][0]["charity_name"] == "No Evidence Org"

    def test_combined_filters(self, signed_in_with_robin, db_session):
        _seed_matches(db_session, "robin", "unadvertised", _fake_rows())
        # has_evidence=true narrows to 3, then status=no_date narrows to 1
        response = signed_in_with_robin.get(
            "/api/candidates/robin/matches?has_evidence=true&status=no date",
        )
        assert response.status_code == 200
        body = response.json()
        # Summary still reports the full dataset.
        assert body["summary"]["total"] == 4
        assert len(body["matches"]) == 1
        assert body["matches"][0]["charity_name"] == "Rolling Choir"

    def test_unrecognised_has_evidence_value_ignored(
        self, signed_in_with_robin, db_session,
    ):
        # If the frontend accidentally passes a weird value, we don't
        # crash — just ignore the filter and return the full list.
        _seed_matches(db_session, "robin", "unadvertised", _fake_rows())
        response = signed_in_with_robin.get(
            "/api/candidates/robin/matches?has_evidence=maybe",
        )
        assert response.status_code == 200
        body = response.json()
        assert body["summary"]["total"] == 4
        assert len(body["matches"]) == 4


def _fake_advertised_rows() -> list[dict]:
    """Tiny in-memory fixture matching the advertised CSV schema —
    role_title / time_commitment / source / match_reasons rather than
    charity_name / evidence_quote. role_url is required as the natural
    identity field for Match.match_key on the advertised side.
    """
    return [
        {
            "role_title": "Trustee – Education",
            "charity_name": "Midlands Academy of Dance & Drama",
            "location": "Remote and occasionally in person (Nottingham)",
            "time_commitment": "Flexible hours",
            "closing_date": "13/05/2026",
            "source": "thirdsector",
            "match_score": "9",
            "match_reasons": "performing-arts cause match (+5); skill keywords (+1)",
            "role_url": "https://jp.thirdsector.co.uk/jobdetail/26628/trustees",
        },
        {
            "role_title": "Board Member",
            "charity_name": "Sansara Choir",
            "location": "London",
            "time_commitment": "4 meetings a year",
            "closing_date": "01/06/2026",
            "source": "reach",
            "match_score": "7",
            "match_reasons": "performing-arts cause match (+5); near home (+1)",
            "role_url": "https://reachvolunteering.org.uk/opp/board-member-sansara",
        },
    ]


class TestAdvertisedMatches:
    def test_returns_advertised_rows_when_type_param_is_advertised(
        self, signed_in_with_robin, db_session,
    ):
        _seed_matches(
            db_session, "robin", "advertised", _fake_advertised_rows(),
        )
        response = signed_in_with_robin.get(
            "/api/candidates/robin/matches?type=advertised",
        )
        assert response.status_code == 200
        body = response.json()
        assert body["type"] == "advertised"
        # Advertised summary is leaner — no evidence/no_evidence keys.
        assert body["summary"]["total"] == 2
        assert "evidence" not in body["summary"]
        assert len(body["matches"]) == 2
        # Highest-scoring row first (score 9 vs 7).
        assert body["matches"][0]["role_title"] == "Trustee – Education"

    def test_unrecognised_type_returns_400(self, signed_in_with_robin):
        response = signed_in_with_robin.get(
            "/api/candidates/robin/matches?type=banana",
        )
        assert response.status_code == 400
        assert "Unknown matches type" in response.json()["detail"]

    def test_unconfigured_advertised_path_returns_404(self, db_session):
        # A candidate with no advertised_matches_csv_path set should
        # cleanly 404 the advertised endpoint, not crash.
        from app.db.models import Candidate
        c = Candidate(
            id="legacy",
            name="Legacy",
            headline="x",
            facts_json=[],
            sections_json=[],
            matches_csv_path="outputs/legacy_matches.csv",
            advertised_matches_csv_path=None,
        )
        db_session.add(c)
        db_session.commit()

        client = _signed_in_client()
        response = client.get("/api/candidates/legacy/matches?type=advertised")
        assert response.status_code == 404
        assert "No advertised matches CSV configured" in response.json()["detail"]

    def test_default_type_is_unadvertised(
        self, signed_in_with_robin, db_session,
    ):
        # Hitting the endpoint without `type` keeps the M1.1 phase 2
        # behaviour: serve the unadvertised data, full filter API.
        _seed_matches(db_session, "robin", "unadvertised", _fake_rows())
        response = signed_in_with_robin.get("/api/candidates/robin/matches")
        assert response.status_code == 200
        body = response.json()
        assert body["type"] == "unadvertised"
        # Evidence column present → the unadvertised summary shape.
        assert body["summary"]["evidence"] == 3
