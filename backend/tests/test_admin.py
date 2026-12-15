"""
Tests for /api/admin/feedback.

The admin feedback-export endpoint is the channel that connects
researcher signal (thumbs-up / thumbs-down) to matcher refinement.
Test layers:
- Auth gate: unauthenticated requests → 401.
- Admin gate: signed-in non-admin → 403.
- Filters: candidate_id / match_type / rating / since narrow the
  result set correctly and compose with AND.
- Format: ?format=csv emits the expected columns + content-type.
- Validation: bad timestamp / bad format → 400.
"""

from datetime import datetime, timedelta, timezone

from app.core.auth import make_session_token
from app.db.models import MatchFeedback
from app.db.seed import seed_robin
from app.main import app
from fastapi.testclient import TestClient

ADMIN_EMAIL = "admin@example.com"
NON_ADMIN_EMAIL = "researcher@trustees-unlimited.co.uk"


def _signed_in_client(email: str = ADMIN_EMAIL) -> TestClient:
    client = TestClient(app)
    client.cookies.set("tm_session", make_session_token(email))
    return client


def _seed_some_feedback(db_session) -> None:
    """Drop a handful of feedback rows for the filter tests. Spans
    two researchers and two ratings so the filter combinations have
    things to discriminate.
    """
    seed_robin(db_session)
    base = datetime(2026, 5, 1, 12, 0, tzinfo=timezone.utc)
    rows = [
        MatchFeedback(
            user_email=ADMIN_EMAIL,
            candidate_id="robin",
            charity_number="11111",
            match_type="unadvertised",
            rating="up",
            comment="Top fit",
            created_at=base,
            updated_at=base,
        ),
        MatchFeedback(
            user_email=ADMIN_EMAIL,
            candidate_id="robin",
            charity_number="22222",
            match_type="unadvertised",
            rating="down",
            comment="Wrong region",
            created_at=base,
            updated_at=base + timedelta(hours=1),
        ),
        MatchFeedback(
            user_email=NON_ADMIN_EMAIL,
            candidate_id="robin",
            charity_number="33333",
            match_type="advertised",
            rating="up",
            comment=None,
            created_at=base,
            updated_at=base + timedelta(hours=2),
        ),
    ]
    db_session.add_all(rows)
    db_session.commit()


# -----------------------------------------------------------
# Auth + admin gates
# -----------------------------------------------------------

class TestAuthAndAdminGates:
    def test_returns_401_without_cookie(self, db_session):  # noqa: ARG002
        fresh = TestClient(app)
        response = fresh.get("/api/admin/feedback")
        assert response.status_code == 401

    def test_returns_403_for_non_admin(self, db_session):
        seed_robin(db_session)
        client = _signed_in_client(NON_ADMIN_EMAIL)
        response = client.get("/api/admin/feedback")
        assert response.status_code == 403
        assert "admin" in response.json()["detail"].lower()

    def test_admin_can_access(self, db_session):
        seed_robin(db_session)
        client = _signed_in_client()  # default = admin email
        response = client.get("/api/admin/feedback")
        assert response.status_code == 200


# -----------------------------------------------------------
# Filters
# -----------------------------------------------------------

class TestFilters:
    def test_no_filters_returns_everything(self, db_session):
        _seed_some_feedback(db_session)
        client = _signed_in_client()
        response = client.get("/api/admin/feedback")
        assert response.status_code == 200
        body = response.json()
        assert body["count"] == 3
        assert len(body["feedback"]) == 3

    def test_filter_by_candidate(self, db_session):
        _seed_some_feedback(db_session)
        client = _signed_in_client()
        response = client.get(
            "/api/admin/feedback?candidate_id=robin",
        )
        body = response.json()
        # All seeded feedback is for Robin.
        assert body["count"] == 3

        response = client.get(
            "/api/admin/feedback?candidate_id=nobody",
        )
        body = response.json()
        assert body["count"] == 0

    def test_filter_by_rating(self, db_session):
        _seed_some_feedback(db_session)
        client = _signed_in_client()
        response = client.get("/api/admin/feedback?rating=down")
        body = response.json()
        assert body["count"] == 1
        assert body["feedback"][0]["charity_number"] == "22222"
        assert body["feedback"][0]["comment"] == "Wrong region"

    def test_filter_by_match_type(self, db_session):
        _seed_some_feedback(db_session)
        client = _signed_in_client()
        response = client.get(
            "/api/admin/feedback?match_type=advertised",
        )
        body = response.json()
        assert body["count"] == 1
        assert body["feedback"][0]["charity_number"] == "33333"

    def test_filter_by_since_cursor(self, db_session):
        _seed_some_feedback(db_session)
        client = _signed_in_client()
        # All three rows are at base + {0,1,2}h. Cursor at +1h30m
        # should leave only the +2h row.
        response = client.get(
            "/api/admin/feedback?since=2026-05-01T13:30:00Z",
        )
        body = response.json()
        assert body["count"] == 1
        assert body["feedback"][0]["charity_number"] == "33333"

    def test_filters_compose_as_and(self, db_session):
        _seed_some_feedback(db_session)
        client = _signed_in_client()
        # Robin + advertised + up = the third row only.
        response = client.get(
            "/api/admin/feedback?"
            "candidate_id=robin&match_type=advertised&rating=up",
        )
        body = response.json()
        assert body["count"] == 1
        assert body["feedback"][0]["charity_number"] == "33333"


# -----------------------------------------------------------
# CSV format
# -----------------------------------------------------------

class TestCsvFormat:
    def test_csv_returns_text_csv_content_type(self, db_session):
        _seed_some_feedback(db_session)
        client = _signed_in_client()
        response = client.get("/api/admin/feedback?format=csv")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/csv")

    def test_csv_has_header_and_data_rows(self, db_session):
        _seed_some_feedback(db_session)
        client = _signed_in_client()
        response = client.get("/api/admin/feedback?format=csv")
        text = response.text
        lines = text.strip().split("\n")
        # Header + 3 data rows = 4 lines.
        assert len(lines) == 4
        assert lines[0].startswith("candidate_id,match_type,rating,charity_number")

    def test_csv_attachment_disposition(self, db_session):
        _seed_some_feedback(db_session)
        client = _signed_in_client()
        response = client.get("/api/admin/feedback?format=csv")
        cd = response.headers.get("content-disposition", "")
        assert "attachment" in cd
        assert "feedback_" in cd
        assert ".csv" in cd

    def test_csv_filename_includes_candidate_filter(self, db_session):
        _seed_some_feedback(db_session)
        client = _signed_in_client()
        response = client.get(
            "/api/admin/feedback?format=csv&candidate_id=robin",
        )
        cd = response.headers.get("content-disposition", "")
        assert "feedback_robin_" in cd


# -----------------------------------------------------------
# Validation
# -----------------------------------------------------------

class TestValidation:
    def test_bad_timestamp_returns_400(self, db_session):
        seed_robin(db_session)
        client = _signed_in_client()
        response = client.get(
            "/api/admin/feedback?since=not-a-date",
        )
        assert response.status_code == 400
        assert "iso" in response.json()["detail"].lower()

    def test_bad_format_returns_400(self, db_session):
        seed_robin(db_session)
        client = _signed_in_client()
        response = client.get("/api/admin/feedback?format=xml")
        assert response.status_code == 400
        assert "format" in response.json()["detail"].lower()
