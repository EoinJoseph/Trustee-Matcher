"""
Tests for /api/candidates/{candidate_id}/feedback.

Five layers, mirroring the patterns in test_matches.py and
test_candidates.py:
- Auth gate: protected endpoints must 401 without a session cookie.
- Candidate gate: endpoint 404s for unknown candidates.
- Validation: bad rating / match_type / missing fields → 400.
- Upsert: PUT-twice produces one row, second wins.
- Listing + delete: GET returns rows in updated_at order; DELETE
  removes the caller's row only.
"""

from app.core.auth import make_session_token
from app.db.models import MatchFeedback
from app.db.seed import seed_robin
from app.main import app
from fastapi.testclient import TestClient

ALLOWED = "researcher@trustees-unlimited.co.uk"
OTHER_ALLOWED = "second@trustees-unlimited.co.uk"


def _signed_in_client(email: str = ALLOWED) -> TestClient:
    client = TestClient(app)
    client.cookies.set("tm_session", make_session_token(email))
    return client


# -----------------------------------------------------------
# Auth gate
# -----------------------------------------------------------

class TestAuthGate:
    def test_get_returns_401_without_cookie(self, db_session):  # noqa: ARG002
        fresh = TestClient(app)
        response = fresh.get("/api/candidates/robin/feedback")
        assert response.status_code == 401

    def test_put_returns_401_without_cookie(self, db_session):  # noqa: ARG002
        fresh = TestClient(app)
        response = fresh.put(
            "/api/candidates/robin/feedback",
            json={
                "charity_number": "12345",
                "match_type": "unadvertised",
                "rating": "up",
            },
        )
        assert response.status_code == 401

    def test_delete_returns_401_without_cookie(self, db_session):  # noqa: ARG002
        fresh = TestClient(app)
        response = fresh.delete(
            "/api/candidates/robin/feedback?match_type=unadvertised&charity_number=12345",
        )
        assert response.status_code == 401


# -----------------------------------------------------------
# Candidate gate — unknown candidate → 404
# -----------------------------------------------------------

class TestCandidateGate:
    def test_get_404s_for_unknown_candidate(self, db_session):  # noqa: ARG002
        client = _signed_in_client()
        response = client.get("/api/candidates/nobody/feedback")
        assert response.status_code == 404
        assert "nobody" in response.json()["detail"].lower()

    def test_put_404s_for_unknown_candidate(self, db_session):  # noqa: ARG002
        client = _signed_in_client()
        response = client.put(
            "/api/candidates/nobody/feedback",
            json={
                "charity_number": "12345",
                "match_type": "unadvertised",
                "rating": "up",
            },
        )
        assert response.status_code == 404


# -----------------------------------------------------------
# Validation — bad input shapes → 400
# -----------------------------------------------------------

class TestValidation:
    def test_rejects_invalid_rating(self, db_session):
        seed_robin(db_session)
        client = _signed_in_client()
        response = client.put(
            "/api/candidates/robin/feedback",
            json={
                "charity_number": "12345",
                "match_type": "unadvertised",
                "rating": "maybe",  # not allowed yet
            },
        )
        assert response.status_code == 400
        assert "rating" in response.json()["detail"].lower()

    def test_rejects_invalid_match_type(self, db_session):
        seed_robin(db_session)
        client = _signed_in_client()
        response = client.put(
            "/api/candidates/robin/feedback",
            json={
                "charity_number": "12345",
                "match_type": "exec_search",  # not in the allowed set yet
                "rating": "up",
            },
        )
        assert response.status_code == 400
        assert "match_type" in response.json()["detail"].lower()

    def test_rejects_missing_charity_number(self, db_session):
        seed_robin(db_session)
        client = _signed_in_client()
        response = client.put(
            "/api/candidates/robin/feedback",
            json={
                "match_type": "unadvertised",
                "rating": "up",
            },
        )
        # Pydantic-level validation kicks in before the route's manual
        # checks → 422 Unprocessable Entity, not 400.
        assert response.status_code == 422


# -----------------------------------------------------------
# Upsert — PUT-twice yields one row, second wins
# -----------------------------------------------------------

class TestUpsert:
    def test_first_put_creates_row(self, db_session):
        seed_robin(db_session)
        client = _signed_in_client()
        response = client.put(
            "/api/candidates/robin/feedback",
            json={
                "charity_number": "12345",
                "match_type": "unadvertised",
                "rating": "up",
                "comment": "Strong fit, board chair vacancy on homepage.",
            },
        )
        assert response.status_code == 200
        body = response.json()
        assert body["charity_number"] == "12345"
        assert body["rating"] == "up"
        assert body["comment"].startswith("Strong fit")
        assert body["user_email"] == ALLOWED

        # Exactly one DB row.
        rows = db_session.query(MatchFeedback).all()
        assert len(rows) == 1
        assert rows[0].rating == "up"

    def test_second_put_updates_in_place(self, db_session):
        seed_robin(db_session)
        client = _signed_in_client()
        # First rating: thumbs up.
        client.put(
            "/api/candidates/robin/feedback",
            json={
                "charity_number": "12345",
                "match_type": "unadvertised",
                "rating": "up",
                "comment": "Initial impression: good.",
            },
        )
        # Second: researcher changes their mind.
        response = client.put(
            "/api/candidates/robin/feedback",
            json={
                "charity_number": "12345",
                "match_type": "unadvertised",
                "rating": "down",
                "comment": "Revised: closing date passed.",
            },
        )
        assert response.status_code == 200
        assert response.json()["rating"] == "down"

        # Still exactly one DB row, with the latest values.
        db_session.expire_all()
        rows = db_session.query(MatchFeedback).all()
        assert len(rows) == 1
        assert rows[0].rating == "down"
        assert rows[0].comment.startswith("Revised")

    def test_different_match_types_dont_collide(self, db_session):
        """An advertised rating and an unadvertised rating on the
        same charity should coexist as two separate rows."""
        seed_robin(db_session)
        client = _signed_in_client()
        for mt in ("unadvertised", "advertised"):
            response = client.put(
                "/api/candidates/robin/feedback",
                json={
                    "charity_number": "12345",
                    "match_type": mt,
                    "rating": "up",
                },
            )
            assert response.status_code == 200

        rows = db_session.query(MatchFeedback).all()
        assert len(rows) == 2
        assert {r.match_type for r in rows} == {"advertised", "unadvertised"}

    def test_accepts_long_url_as_advertised_identity(self, db_session):
        """Advertised matches use the role URL as the stable identity
        because the advertised CSV has no charity_number column.
        URLs trivially exceed the 32-char width the column was first
        sized for; widening to 500 in migration 85042f31cc15 fixed
        that. Lock the regression so it can't slip back."""
        seed_robin(db_session)
        client = _signed_in_client()
        long_url = (
            "https://www.charityjob.co.uk/charity-jobs/"
            "extremely-long-charity-name-trust-foundation-uk/"
            "trustee-with-very-detailed-role-title-and-many-words"
        )
        # Sanity check the test URL actually IS longer than 32 chars,
        # otherwise the test isn't testing what it claims to.
        assert len(long_url) > 32

        response = client.put(
            "/api/candidates/robin/feedback",
            json={
                "charity_number": long_url,
                "match_type": "advertised",
                "rating": "up",
            },
        )
        assert response.status_code == 200
        assert response.json()["charity_number"] == long_url

    def test_different_users_get_separate_rows(self, db_session):
        """Two researchers rating the same match should produce two
        independent rows, neither overwriting the other."""
        seed_robin(db_session)
        client_a = _signed_in_client(ALLOWED)
        client_b = _signed_in_client(OTHER_ALLOWED)

        for client in (client_a, client_b):
            client.put(
                "/api/candidates/robin/feedback",
                json={
                    "charity_number": "12345",
                    "match_type": "unadvertised",
                    "rating": "up",
                },
            )

        rows = db_session.query(MatchFeedback).all()
        assert len(rows) == 2
        assert {r.user_email for r in rows} == {ALLOWED, OTHER_ALLOWED}


# -----------------------------------------------------------
# Listing + delete
# -----------------------------------------------------------

class TestListAndDelete:
    def test_list_returns_all_feedback_for_candidate(self, db_session):
        seed_robin(db_session)
        client = _signed_in_client()
        # Drop two ratings.
        for charity_number in ("11111", "22222"):
            client.put(
                "/api/candidates/robin/feedback",
                json={
                    "charity_number": charity_number,
                    "match_type": "unadvertised",
                    "rating": "up",
                },
            )

        response = client.get("/api/candidates/robin/feedback")
        assert response.status_code == 200
        body = response.json()
        assert body["candidate"] == "robin"
        assert len(body["feedback"]) == 2
        charity_numbers = {f["charity_number"] for f in body["feedback"]}
        assert charity_numbers == {"11111", "22222"}

    def test_delete_removes_callers_row(self, db_session):
        seed_robin(db_session)
        client = _signed_in_client()
        client.put(
            "/api/candidates/robin/feedback",
            json={
                "charity_number": "12345",
                "match_type": "unadvertised",
                "rating": "up",
            },
        )

        response = client.delete(
            "/api/candidates/robin/feedback?match_type=unadvertised&charity_number=12345",
        )
        assert response.status_code == 200
        assert response.json() == {"deleted": True}

        rows = db_session.query(MatchFeedback).all()
        assert len(rows) == 0

    def test_delete_idempotent_when_row_missing(self, db_session):
        seed_robin(db_session)
        client = _signed_in_client()
        # Nothing in the DB — delete should still 200, deleted=False.
        response = client.delete(
            "/api/candidates/robin/feedback?match_type=unadvertised&charity_number=12345",
        )
        assert response.status_code == 200
        assert response.json() == {"deleted": False}

    def test_delete_works_with_url_shaped_charity_number(self, db_session):
        """Advertised matches use the role URL as their identity, which
        contains forward slashes. Originally DELETE put charity_number
        in the URL path and Starlette decoded %2F back to /, breaking
        route matching. Lock the regression so we don't reintroduce
        that bug — query-string charity_number must work for any value.
        """
        seed_robin(db_session)
        client = _signed_in_client()
        url = (
            "https://www.charityjob.co.uk/charity-jobs/example/"
            "very-long-trustee-role?id=123&utm=campaign"
        )

        # First create the row.
        client.put(
            "/api/candidates/robin/feedback",
            json={
                "charity_number": url,
                "match_type": "advertised",
                "rating": "up",
            },
        )

        # Then delete it. Use TestClient's params= so it does the URL
        # encoding properly (mirrors what URLSearchParams does in JS).
        response = client.delete(
            "/api/candidates/robin/feedback",
            params={"match_type": "advertised", "charity_number": url},
        )
        assert response.status_code == 200
        assert response.json() == {"deleted": True}

        # Confirm the row is actually gone, not just a misleading
        # success response.
        rows = db_session.query(MatchFeedback).all()
        assert len(rows) == 0

    def test_delete_doesnt_remove_other_users_row(self, db_session):
        """Researcher A deleting their rating must not touch
        researcher B's rating on the same match."""
        seed_robin(db_session)
        client_a = _signed_in_client(ALLOWED)
        client_b = _signed_in_client(OTHER_ALLOWED)

        for client in (client_a, client_b):
            client.put(
                "/api/candidates/robin/feedback",
                json={
                    "charity_number": "12345",
                    "match_type": "unadvertised",
                    "rating": "up",
                },
            )

        # A deletes their rating.
        client_a.delete("/api/candidates/robin/feedback?match_type=unadvertised&charity_number=12345")

        # B's row survives.
        rows = db_session.query(MatchFeedback).all()
        assert len(rows) == 1
        assert rows[0].user_email == OTHER_ALLOWED


class TestMatchIdSoftFK:
    """Phase 5c — match_feedback.match_id is the soft FK to matches.id.

    Three behaviours to lock down:
      1. When a corresponding Match exists, upsert populates match_id.
      2. When no Match exists yet (feedback left before backfill,
         or for a charity not yet in the matcher's pool), match_id
         stays NULL — the feedback row is still valid.
      3. ON DELETE SET NULL: if the matcher re-runs and the previous
         Match row is deleted, the feedback's match_id is set to NULL
         but the feedback row itself survives.
    """

    def _seed_match(self, db_session, candidate_id, match_type, key):
        """Tiny helper — drop a Match row in for the given key."""
        from app.db.models import Match
        m = Match(
            candidate_id=candidate_id,
            match_type=match_type,
            match_key=key,
            charity_name="Test Charity",
            payload_json={"charity_name": "Test Charity"},
        )
        db_session.add(m)
        db_session.commit()
        return m

    def test_upsert_populates_match_id_when_match_exists(self, db_session):
        seed_robin(db_session)
        match = self._seed_match(
            db_session, "robin", "unadvertised", "1234567",
        )

        client = _signed_in_client()
        client.put(
            "/api/candidates/robin/feedback",
            json={
                "charity_number": "1234567",
                "match_type": "unadvertised",
                "rating": "up",
            },
        )

        row = db_session.query(MatchFeedback).one()
        assert row.match_id == match.id

    def test_upsert_leaves_match_id_null_when_no_match_exists(self, db_session):
        """Researcher might rate a match that's been backfilled to the
        DB but somehow not yet present (race), or feedback might
        survive a Match delete with no replacement. Either way we
        shouldn't error — just leave match_id NULL."""
        seed_robin(db_session)

        client = _signed_in_client()
        client.put(
            "/api/candidates/robin/feedback",
            json={
                "charity_number": "9999999",  # no Match exists
                "match_type": "unadvertised",
                "rating": "down",
                "comment": "wrong area",
            },
        )

        row = db_session.query(MatchFeedback).one()
        assert row.match_id is None
        # Feedback still works even without the FK populated.
        assert row.rating == "down"
        assert row.comment == "wrong area"

    def test_repeat_upsert_re_resolves_match_id(self, db_session):
        """If the matcher re-runs between two feedback writes, the
        Match row id changes. The second upsert should re-resolve
        and update match_id rather than holding onto the dead one.

        SQLite's `INTEGER PRIMARY KEY` recycles row ids by default,
        which makes "old id" and "new id" sometimes happen to match
        in tiny test scenarios. To force them different we pre-seed
        a "spacer" match for an unrelated charity, deleting the
        original between the two upserts so the new match's id
        increments past the spacer's.
        """
        seed_robin(db_session)
        first_match = self._seed_match(
            db_session, "robin", "unadvertised", "1234567",
        )
        # Spacer to advance the autoincrement counter.
        self._seed_match(
            db_session, "robin", "unadvertised", "_spacer_99",
        )

        client = _signed_in_client()
        client.put(
            "/api/candidates/robin/feedback",
            json={
                "charity_number": "1234567",
                "match_type": "unadvertised",
                "rating": "up",
            },
        )
        first_feedback_match_id = (
            db_session.query(MatchFeedback).one().match_id
        )
        assert first_feedback_match_id == first_match.id

        # Simulate a matcher re-run: delete the old match, insert a
        # fresh one with the same key. Because of the spacer the
        # new id will be different from `first_match.id`.
        db_session.delete(first_match)
        db_session.commit()
        new_match = self._seed_match(
            db_session, "robin", "unadvertised", "1234567",
        )
        assert new_match.id != first_match.id

        # Researcher updates their rating.
        client.put(
            "/api/candidates/robin/feedback",
            json={
                "charity_number": "1234567",
                "match_type": "unadvertised",
                "rating": "down",
            },
        )

        row = (
            db_session.query(MatchFeedback)
            .filter_by(charity_number="1234567")
            .one()
        )
        # match_id has been re-resolved to the new match's id.
        assert row.match_id == new_match.id
        assert row.match_id != first_feedback_match_id
        assert row.rating == "down"

    def test_match_delete_sets_feedback_match_id_to_null(self, db_session):
        """The FK has ON DELETE SET NULL — locking down the actual
        behaviour at the DB level rather than just trusting the
        migration. When a Match is deleted, feedback rows pointing
        at it survive with match_id=NULL."""
        seed_robin(db_session)
        match = self._seed_match(
            db_session, "robin", "unadvertised", "1234567",
        )

        # Create feedback linked to the match.
        client = _signed_in_client()
        client.put(
            "/api/candidates/robin/feedback",
            json={
                "charity_number": "1234567",
                "match_type": "unadvertised",
                "rating": "up",
                "comment": "great fit",
            },
        )
        row_id = db_session.query(MatchFeedback).one().id

        # Delete the match (simulates a matcher re-run dropping it).
        db_session.delete(match)
        db_session.commit()

        # Feedback survives with match_id=NULL but everything else
        # intact.
        from app.db.models import MatchFeedback as MF
        survivor = db_session.get(MF, row_id)
        assert survivor is not None
        assert survivor.match_id is None
        assert survivor.rating == "up"
        assert survivor.comment == "great fit"
        assert survivor.charity_number == "1234567"
