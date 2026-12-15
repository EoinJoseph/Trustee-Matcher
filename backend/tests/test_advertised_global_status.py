"""
Tests for the global advertised-run status — the single-source-of-
truth that all candidate detail pages and the candidates list page
poll to render the in-flight progress bar / banner.

Three layers:
  1. The status helpers (mark_global_started / progress / completed
     / failed / read_global_status) round-trip correctly.
  2. The /api/match-runs/advertised/global-status endpoint returns
     the right shape — including {status: null} when no run has
     ever happened, and the staleness rewrite for an in-flight
     row whose updated_at is older than 8 minutes.
  3. Auth gate — endpoint requires a signed-in researcher.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from app.core.auth import make_session_token
from app.main import app
from fastapi.testclient import TestClient

ALLOWED_EMAIL = "researcher@trustees-unlimited.co.uk"
GLOBAL_STATUS_URL = "/api/match-runs/advertised/global-status"


@pytest.fixture(autouse=True)
def _isolated_global_status(tmp_path, monkeypatch):
    """Point the global status path at a tmp file for every test so
    they don't share state through outputs/global_advertised_run_status.json
    (which would also pick up state from the dev / live runs)."""
    from app.matcher import advertised_run_status as ars
    fake_path = tmp_path / "global_status.json"
    monkeypatch.setattr(ars, "GLOBAL_STATUS_PATH", fake_path)
    yield


def _signed_in_client() -> TestClient:
    client = TestClient(app)
    client.cookies.set("tm_session", make_session_token(ALLOWED_EMAIL))
    return client


# --- helpers round-trip -----------------------------------------------


class TestStatusHelpers:
    def test_mark_started_then_read(self):
        from app.matcher.advertised_run_status import (
            mark_global_started,
            read_global_status,
        )
        mark_global_started(
            status="queued", stage_label="Starting advertised match",
        )
        s = read_global_status()
        assert s is not None
        assert s["status"] == "queued"
        assert s["stage_label"] == "Starting advertised match"
        assert "started_at" in s
        assert "updated_at" in s
        # mark_started clears any previous progress / completed_at /
        # error so a fresh run doesn't inherit stale fields.
        assert s.get("progress") is None
        assert s.get("completed_at") is None

    def test_mark_progress_merges_into_existing(self):
        from app.matcher.advertised_run_status import (
            mark_global_progress,
            mark_global_started,
            read_global_status,
        )
        mark_global_started(status="refreshing", stage_label="x")
        mark_global_progress(
            current=3, total=8,
            current_source="Reach Volunteering",
            stage_label="Refreshing Reach Volunteering",
        )
        s = read_global_status()
        assert s["status"] == "refreshing"  # untouched by progress write
        assert s["progress"] == {"current": 3, "total": 8}
        assert s["current_source"] == "Reach Volunteering"
        assert s["stage_label"] == "Refreshing Reach Volunteering"

    def test_mark_completed_clears_error(self):
        from app.matcher.advertised_run_status import (
            mark_global_completed,
            mark_global_started,
            read_global_status,
        )
        mark_global_started(status="queued", stage_label="x")
        mark_global_completed()
        s = read_global_status()
        assert s["status"] == "completed"
        assert s["error"] is None
        assert "completed_at" in s

    def test_mark_failed_records_error(self):
        from app.matcher.advertised_run_status import (
            mark_global_failed,
            mark_global_started,
            read_global_status,
        )
        mark_global_started(status="queued", stage_label="x")
        mark_global_failed("scraper crashed")
        s = read_global_status()
        assert s["status"] == "failed"
        assert s["error"] == "scraper crashed"

    def test_read_returns_none_when_no_run_ever_happened(self):
        from app.matcher.advertised_run_status import read_global_status
        # Fixture isolated tmp path → no file exists.
        assert read_global_status() is None


# --- API endpoint -----------------------------------------------------


class TestGlobalStatusEndpoint:
    def test_returns_null_status_when_no_run(self, db_session):  # noqa: ARG002
        client = _signed_in_client()
        r = client.get(GLOBAL_STATUS_URL)
        assert r.status_code == 200
        # Frontend's no-banner branch keys on `status: null`.
        assert r.json() == {"status": None}

    def test_returns_in_flight_status_during_run(self, db_session):  # noqa: ARG002
        from app.matcher.advertised_run_status import (
            mark_global_progress,
            mark_global_started,
        )
        mark_global_started(status="refreshing", stage_label="x")
        mark_global_progress(current=2, total=7, stage_label="Refreshing Reach")

        client = _signed_in_client()
        body = client.get(GLOBAL_STATUS_URL).json()
        assert body["status"] == "refreshing"
        assert body["progress"] == {"current": 2, "total": 7}
        assert body["stage_label"] == "Refreshing Reach"

    def test_returns_completed_after_success(self, db_session):  # noqa: ARG002
        from app.matcher.advertised_run_status import (
            mark_global_completed,
            mark_global_started,
        )
        mark_global_started(status="queued", stage_label="x")
        mark_global_completed()

        client = _signed_in_client()
        body = client.get(GLOBAL_STATUS_URL).json()
        assert body["status"] == "completed"

    def test_rewrites_stale_in_flight_status(self, db_session):  # noqa: ARG002
        """An 'in-flight' status whose updated_at is more than ~8 min
        old gets rewritten to 'stale' so a hung wrapper doesn't pin
        the UI's progress bar forever.

        Manually writes the status file with a 30-minutes-ago
        updated_at because the helper functions always overwrite
        updated_at to now() — we need to bypass them to simulate
        the "stuck" wrapper case.
        """
        import json

        from app.matcher.advertised_run_status import GLOBAL_STATUS_PATH
        old_ts = (
            datetime.now(timezone.utc) - timedelta(minutes=30)
        ).isoformat()
        GLOBAL_STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
        GLOBAL_STATUS_PATH.write_text(
            json.dumps({
                "status": "matching",
                "stage_label": "Scoring matches for robin",
                "started_at": old_ts,
                "updated_at": old_ts,
                "completed_at": None,
                "error": None,
            }),
        )

        client = _signed_in_client()
        body = client.get(GLOBAL_STATUS_URL).json()
        assert body["status"] == "stale"
        assert "stale_after_seconds" in body


class TestAuth:
    def test_returns_401_without_cookie(self, db_session):  # noqa: ARG002
        fresh = TestClient(app)
        r = fresh.get(GLOBAL_STATUS_URL)
        assert r.status_code == 401
