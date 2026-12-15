"""
Tests for /api/candidates and /api/candidates/{id}.

Covers:
- Auth gate: unauthenticated requests get 401.
- List endpoint returns the seeded candidate(s).
- Detail endpoint returns the full brief for known IDs.
- Detail endpoint returns 404 for unknown IDs.
- The seed_robin helper is idempotent (insert + update behave).

Also exercises the DB layer end-to-end since these tests hit the
real engine + session machinery via the FastAPI dependency
override path the rest of the test suite uses.
"""

from app.core.auth import make_session_token
from app.db.models import Candidate
from app.db.seed import CASEY_BRIEF, ROBIN_BRIEF, seed_all, seed_robin
from app.main import app
from fastapi.testclient import TestClient

ALLOWED = "researcher@trustees-unlimited.co.uk"


def _signed_in_client() -> TestClient:
    client = TestClient(app)
    client.cookies.set("tm_session", make_session_token(ALLOWED))
    return client


class TestSeedRobin:
    def test_inserts_when_missing(self, db_session):
        candidate = seed_robin(db_session)
        assert candidate.id == "robin"
        assert candidate.name == "Robin"
        assert len(candidate.facts_json) == 5
        assert len(candidate.sections_json) == 4

    def test_preserves_edits_when_present(self, db_session):
        """After M1.1.5 the seed is insert-only: existing rows are
        left alone so researcher edits via the API survive across
        backend restarts. This test was previously asserting the
        opposite (overwrite-on-reseed) — that was exactly the bug
        the edit-flow uncovered, so the assertion direction is now
        flipped."""
        first = seed_robin(db_session)
        original_created = first.created_at

        # Simulate a researcher editing Robin's headline via the
        # API. The next seed call (e.g. on backend restart) must
        # preserve that edit, not overwrite it.
        first.headline = "researcher-edited headline"
        db_session.commit()

        second = seed_robin(db_session)
        assert second.headline == "researcher-edited headline"
        assert second.created_at == original_created  # untouched

    def test_backfills_null_matcher_profile_on_existing_row(self, db_session):
        """Narrow carve-out: if the existing row has matcher_profile_json
        IS NULL, the seed populates it from the in-memory registry.
        Regression for the Casey bug — he was re-seeded as a
        placeholder before main.py had a CASEY entry, so his profile
        stayed NULL across backend restarts and the matcher silently
        skipped him.
        """
        from app.db.seed import seed_casey

        # Simulate the buggy state: Casey's row exists but has NULL
        # matcher_profile_json (the position the original placeholder
        # seed left him in).
        first = seed_casey(db_session)
        first.matcher_profile_json = None
        first.headline = "researcher-edited headline"
        db_session.commit()
        assert first.matcher_profile_json is None

        # Re-seed (simulating a backend restart). The narrow
        # backfill path should populate the profile from the
        # in-memory registry without touching anything else.
        second = seed_casey(db_session)
        assert second.matcher_profile_json is not None
        # Still preserves the researcher's headline edit.
        assert second.headline == "researcher-edited headline"

    def test_does_not_overwrite_existing_matcher_profile(self, db_session):
        """The narrow backfill above only fires on NULL. If a
        researcher has edited the profile via the API, the seed
        must leave it alone — even if the in-memory registry
        version is different."""
        from app.db.seed import seed_robin

        first = seed_robin(db_session)
        # Researcher-edited profile (different from the registry).
        edited_profile = {"researcher_edited": True, "marker": "alpha"}
        first.matcher_profile_json = edited_profile
        db_session.commit()

        second = seed_robin(db_session)
        assert second.matcher_profile_json == edited_profile


class TestSeedAll:
    def test_seeds_canonical_candidates(self, db_session):
        results = seed_all(db_session)
        # Two canonical candidates: Robin (real, source-of-truth
        # for the matcher pipeline) and Casey (real, used as the
        # matcher-quality validation baseline). The earlier "Jane Doe"
        # placeholder was removed once the create-candidate form
        # made researcher-driven candidates the right way to demo
        # the multi-candidate UI.
        assert len(results) == 2
        ids = {c.id for c in results}
        assert ids == {
            ROBIN_BRIEF["id"],
            CASEY_BRIEF["id"],
        }

    def test_idempotent(self, db_session):
        # Running twice should leave the same two rows in place,
        # not duplicate them.
        seed_all(db_session)
        seed_all(db_session)
        from app.db.models import Candidate
        rows = db_session.query(Candidate).all()
        assert len(rows) == 2


class TestListCandidates:
    def test_returns_401_without_cookie(self, db_session):  # noqa: ARG002 — fixture required
        fresh = TestClient(app)
        response = fresh.get("/api/candidates")
        assert response.status_code == 401

    def test_returns_seeded_candidates(self, db_session):
        seed_robin(db_session)
        client = _signed_in_client()
        response = client.get("/api/candidates")
        assert response.status_code == 200
        body = response.json()
        ids = [c["id"] for c in body["candidates"]]
        assert "robin" in ids

        # Each row carries enough for the list page to render a
        # one-line subtitle without a second roundtrip per candidate.
        robin_row = next(c for c in body["candidates"] if c["id"] == "robin")
        assert robin_row["name"] == "Robin"
        assert robin_row["headline"].startswith("Aged 54")


class TestGetCandidate:
    def test_returns_full_brief(self, db_session):
        seed_robin(db_session)
        client = _signed_in_client()
        response = client.get("/api/candidates/robin")
        assert response.status_code == 200
        body = response.json()
        assert body["id"] == "robin"
        assert body["name"] == "Robin"
        # Spot-check the headline starts the way the brief does so we
        # know the JSON traversal is intact.
        assert body["headline"].startswith("Aged 54")
        assert isinstance(body["facts"], list)
        assert len(body["facts"]) == 5
        assert isinstance(body["sections"], list)
        assert len(body["sections"]) == 4

    def test_returns_404_for_unknown(self, db_session):
        seed_robin(db_session)
        client = _signed_in_client()
        response = client.get("/api/candidates/jane")
        assert response.status_code == 404

    def test_returns_401_without_cookie(self, db_session):
        seed_robin(db_session)
        fresh = TestClient(app)
        response = fresh.get("/api/candidates/robin")
        assert response.status_code == 401


# Minimal valid create payload — used by every test below.
def _create_payload(**overrides) -> dict:
    payload = {
        "name": "Alex Smith",
        "headline": "Senior partner looking for first trusteeship.",
        "facts": [
            {"label": "Looking for", "value": "Education charity"},
            {"label": "Lives", "value": "Manchester"},
        ],
        "sections": [
            {"heading": "Motivation", "body": "Wants to give back."},
        ],
        "filter_name_keywords": ["education", "school", "university"],
        "filter_geo_keywords": ["manchester", "north west", "uk-wide"],
        "reachable_keywords": ["manchester", "north west"],
        "near_home_keywords": ["manchester"],
        "travel_city_keywords": ["leeds", "liverpool"],
        "primary_cause_keywords": ["education", "school"],
        "primary_cause_label": "education cause match",
        "primary_cause_score": 5,
        "skill_keywords": ["governance", "finance"],
        "avoid_role_titles": ["treasurer"],
    }
    payload.update(overrides)
    return payload


class TestCreateCandidate:
    def test_creates_candidate_with_compiled_matcher_profile(self, db_session):
        client = _signed_in_client()
        response = client.post("/api/candidates", json=_create_payload())
        assert response.status_code == 201
        body = response.json()
        assert body["id"] == "alex-smith"  # auto-slugified from name
        assert body["name"] == "Alex Smith"

        # Round-trip via the detail endpoint to confirm persistence.
        detail = client.get("/api/candidates/alex-smith")
        assert detail.status_code == 200
        assert detail.json()["headline"].startswith("Senior partner")

        # Matcher profile should have been compiled to regex strings.
        from app.db.models import Candidate
        row = db_session.get(Candidate, "alex-smith")
        assert row.matcher_profile_json is not None
        mp = row.matcher_profile_json
        # Spot-check: the keyword 'education' should appear in the
        # compiled name_keywords regex.
        assert "education" in mp["matcher"]["shortlist_filter"]["name_keywords"]
        # Multi-word keywords use `[\s-]*` for the space so they
        # match the same word with a space, with a hyphen, or
        # fused into one word ("north west" / "north-west" /
        # "northwest" all hit). Real bug this fixes: a researcher's
        # "cyber security" keyword wasn't matching descriptions
        # that wrote "cybersecurity".
        assert r"north[\s-]*west" in mp["matcher"]["geography"]["reachable"]

    def test_multi_word_keywords_match_no_space_and_hyphenated_variants(
        self, db_session,  # noqa: ARG002
    ):
        """Regression for the cyber-security match miss. The keyword
        'cyber security' should compile to a regex that matches the
        haystack regardless of whether it's written as 'cyber
        security', 'cyber-security', or 'cybersecurity'."""
        import re

        from app.api.candidates import _kw_list_to_regex

        pattern = re.compile(_kw_list_to_regex(["cyber security"]), re.IGNORECASE)
        assert pattern.search("Looking for cyber security trustee.")
        assert pattern.search("Volunteers wanted at our cyber-security charity.")
        assert pattern.search("Strategic guidance on cybersecurity.")
        # Same regex still rejects unrelated words that happen to
        # contain "cyber" — word boundaries are still enforced.
        assert not pattern.search("Cyberpunk role at a security firm.")

    def test_explicit_id_overrides_slug(self, db_session):  # noqa: ARG002
        client = _signed_in_client()
        payload = _create_payload(id="alex")
        response = client.post("/api/candidates", json=payload)
        assert response.status_code == 201
        assert response.json()["id"] == "alex"

    def test_duplicate_id_returns_409(self, db_session):
        seed_robin(db_session)
        client = _signed_in_client()
        payload = _create_payload(id="robin")
        response = client.post("/api/candidates", json=payload)
        assert response.status_code == 409

    def test_blank_name_rejected(self, db_session):  # noqa: ARG002
        client = _signed_in_client()
        payload = _create_payload(name="!!!", id="")
        response = client.post("/api/candidates", json=payload)
        assert response.status_code == 400

    def test_empty_keyword_list_compiles_to_no_match(self, db_session):  # noqa: ARG002
        client = _signed_in_client()
        payload = _create_payload(
            id="kw-test",
            primary_cause_keywords=[],
        )
        response = client.post("/api/candidates", json=payload)
        assert response.status_code == 201

        # Empty primary_cause_keywords → impossible-match regex `$.^`
        # so the matcher cleanly produces no matches rather than
        # raising on a malformed pattern.
        from app.db.models import Candidate
        row = db_session.get(Candidate, "kw-test")
        pattern = row.matcher_profile_json["matcher"]["scoring"]["primary_cause"][
            "pattern"
        ]
        assert pattern == r"$.^"

    def test_returns_401_without_cookie(self, db_session):  # noqa: ARG002
        fresh = TestClient(app)
        response = fresh.post("/api/candidates", json=_create_payload())
        assert response.status_code == 401


class TestTriggerMatchRun:
    def test_unknown_candidate_returns_404(self, db_session):
        seed_robin(db_session)  # only robin
        client = _signed_in_client()
        response = client.post("/api/candidates/jane/match-runs/advertised")
        assert response.status_code == 404

    def test_unknown_run_type_returns_400(self, db_session):
        seed_robin(db_session)
        client = _signed_in_client()
        response = client.post("/api/candidates/robin/match-runs/banana")
        assert response.status_code == 400

    def test_returns_401_without_cookie(self, db_session):
        seed_robin(db_session)
        fresh = TestClient(app)
        response = fresh.post("/api/candidates/robin/match-runs/advertised")
        assert response.status_code == 401

    def test_409_when_advertised_already_in_flight(self, db_session, tmp_path, monkeypatch):
        """Per-candidate advertised guard: spawning a fresh run while
        the previous one is still running used to silently double-fire
        Sonnet across the same candidate. Now returns 409 Conflict
        with a "cancel first" message."""
        import json

        from app.matcher.advertised_run_status import status_path_for

        seed_robin(db_session)
        client = _signed_in_client()

        # Simulate Robin's previous advertised run still being live.
        status_file = status_path_for("robin")
        status_file.parent.mkdir(parents=True, exist_ok=True)
        with status_file.open("w") as fh:
            json.dump({"status": "matching", "candidate_id": "robin"}, fh)
        try:
            response = client.post("/api/candidates/robin/match-runs/advertised")
            assert response.status_code == 409
            body = response.json()
            assert "already in flight" in body["detail"].lower()
        finally:
            # Reset state so other tests don't see a stuck "matching" status.
            status_file.unlink(missing_ok=True)

    def test_409_when_unadvertised_already_in_flight(self, db_session):
        """Same shape on the unadvertised side."""
        import json

        from app.matcher.match_run_status import status_path_for

        seed_robin(db_session)
        client = _signed_in_client()

        status_file = status_path_for("robin")
        status_file.parent.mkdir(parents=True, exist_ok=True)
        with status_file.open("w") as fh:
            json.dump({"status": "scanning", "candidate_id": "robin"}, fh)
        try:
            response = client.post("/api/candidates/robin/match-runs/unadvertised")
            assert response.status_code == 409
            assert "already in flight" in response.json()["detail"].lower()
        finally:
            status_file.unlink(missing_ok=True)

    def test_stale_status_counts_as_not_in_flight(self):
        """11 Nov 2026: a deploy restarted the server mid charity run. The
        page showed "interrupted" but the trigger kept 409ing because its
        guard ignored the age of the status. Old in-flight statuses must
        not block a fresh run."""
        from datetime import datetime, timedelta, timezone

        from app.api.candidates import (
            _STALE_ADVERTISED_RUN_AFTER_SECONDS,
            _STALE_RUN_AFTER_SECONDS,
            _is_stale,
        )

        now = datetime.now(timezone.utc)
        old = {"status": "scanning", "updated_at": (now - timedelta(hours=2)).isoformat()}
        fresh = {"status": "scanning", "updated_at": (now - timedelta(minutes=2)).isoformat()}
        assert _is_stale(old, _STALE_RUN_AFTER_SECONDS)
        assert not _is_stale(fresh, _STALE_RUN_AFTER_SECONDS)
        assert _is_stale(old, _STALE_ADVERTISED_RUN_AFTER_SECONDS)
        assert not _is_stale({"status": "scanning"}, _STALE_RUN_AFTER_SECONDS)  # no timestamp: keep guarding
        assert not _is_stale({"updated_at": "nonsense"}, _STALE_RUN_AFTER_SECONDS)

    def test_completed_status_does_not_block_fresh_run(self, db_session):
        """A previous run that completed cleanly is a terminal state —
        the guard must NOT block a fresh run. Same goes for cancelled
        / failed / stale (covered by the union below)."""
        import json

        from app.matcher.advertised_run_status import status_path_for

        seed_robin(db_session)
        client = _signed_in_client()

        # Simulate a completed previous run — should NOT block a new one.
        status_file = status_path_for("robin")
        status_file.parent.mkdir(parents=True, exist_ok=True)
        with status_file.open("w") as fh:
            json.dump({"status": "completed", "candidate_id": "robin"}, fh)
        try:
            response = client.post("/api/candidates/robin/match-runs/advertised")
            # 202 = accepted, the new run spawned. The actual subprocess
            # will fail in CI because the matcher script lookup may not
            # resolve cleanly, but the GUARD at least let it through —
            # which is what this test pins.
            assert response.status_code in {200, 202, 500}
            # If 500 it's from the subprocess spawn, not the guard.
            if response.status_code == 500:
                assert "already in flight" not in response.json()["detail"].lower()
        finally:
            status_file.unlink(missing_ok=True)


# ----------------------------------------------------------------------
# M1.1.5 — Edit / archive / unarchive / delete
# ----------------------------------------------------------------------

ADMIN_EMAIL = "admin@example.com"


def _admin_signed_in_client() -> TestClient:
    """Authenticated TestClient with the admin email — needed for the
    DELETE endpoint, which is gated to ADMIN_EMAILS."""
    from app.core.auth import make_session_token
    client = TestClient(app)
    client.cookies.set("tm_session", make_session_token(ADMIN_EMAIL))
    return client


class TestUpdateCandidate:
    def test_updates_brief_and_matcher_profile(self, db_session):
        # Create a candidate, then PUT a different payload at it.
        # The persisted row should reflect the new payload wholesale.
        client = _signed_in_client()
        client.post("/api/candidates", json=_create_payload())

        new_payload = _create_payload(
            name="Alex Smith",  # same name keeps id stable
            headline="Updated headline",
            primary_cause_keywords=["arts", "music"],
            primary_cause_label="arts cause match",
        )
        response = client.put(
            "/api/candidates/alex-smith", json=new_payload,
        )
        assert response.status_code == 200
        body = response.json()
        assert body["headline"] == "Updated headline"
        assert "updated_at" in body

        row = db_session.get(Candidate, "alex-smith")
        assert row.headline == "Updated headline"
        # Matcher profile actually changed — the regex now includes
        # the new keywords.
        cause_pattern = (
            row.matcher_profile_json["matcher"]["scoring"]
            ["primary_cause"]["pattern"]
        )
        assert "arts" in cause_pattern
        assert "music" in cause_pattern

    def test_unknown_candidate_returns_404(self, db_session):  # noqa: ARG002
        client = _signed_in_client()
        response = client.put(
            "/api/candidates/nobody", json=_create_payload(),
        )
        assert response.status_code == 404

    def test_returns_401_without_cookie(self, db_session):
        seed_robin(db_session)
        fresh = TestClient(app)
        response = fresh.put(
            "/api/candidates/robin", json=_create_payload(),
        )
        assert response.status_code == 401

    def test_edit_actually_reaches_the_matcher(self, db_session):
        """Regression — if an edit doesn't surface in
        `get_candidate()` (which the matcher calls to read the
        profile), researcher edits silently no-op. This was the bug
        that bit Jane Doe's geography edit on first user test: the old
        `get_candidate` checked the in-memory _CANDIDATES registry
        first and never reached the DB for built-in candidates.

        Locks in: after PUT /candidates/{id}, the matcher's
        `get_candidate` returns the freshly-edited profile, not the
        hardcoded original.
        """
        from app.matcher.main import get_candidate as matcher_get_candidate

        seed_robin(db_session)

        # Pre-edit baseline. Use a single-word sentinel that the
        # regex compiler won't escape, so the substring check is
        # straightforward (hyphens get backslash-escaped in the
        # compiled regex, which would defeat the in-check below).
        before = matcher_get_candidate("robin")
        before_pattern = before["matcher"]["geography"]["reachable"]
        assert "alphaeditsentinel" not in before_pattern

        # Edit Robin's reachable_keywords to include the sentinel.
        client = _signed_in_client()
        edit_payload = _create_payload(
            name="Robin",
            reachable_keywords=["alphaeditsentinel", "london"],
        )
        response = client.put("/api/candidates/robin", json=edit_payload)
        assert response.status_code == 200

        # Matcher should now see the edited profile.
        after = matcher_get_candidate("robin")
        after_pattern = after["matcher"]["geography"]["reachable"]
        assert "alphaeditsentinel" in after_pattern


class TestArchive:
    def test_archive_sets_timestamp(self, db_session):
        seed_robin(db_session)
        client = _signed_in_client()
        response = client.post("/api/candidates/robin/archive")
        assert response.status_code == 200
        body = response.json()
        assert body["id"] == "robin"
        assert body["archived_at"] is not None
        # Timestamp round-trips as ISO 8601.
        from datetime import datetime
        datetime.fromisoformat(body["archived_at"])

        row = db_session.get(Candidate, "robin")
        assert row.archived_at is not None

    def test_archive_is_idempotent(self, db_session):
        seed_robin(db_session)
        client = _signed_in_client()
        first = client.post("/api/candidates/robin/archive").json()
        second = client.post("/api/candidates/robin/archive").json()
        # Same timestamp on the second call — re-archiving is a no-op.
        assert first["archived_at"] == second["archived_at"]

    def test_archive_unknown_candidate_returns_404(self, db_session):  # noqa: ARG002
        client = _signed_in_client()
        response = client.post("/api/candidates/nobody/archive")
        assert response.status_code == 404

    def test_unarchive_clears_timestamp(self, db_session):
        seed_robin(db_session)
        client = _signed_in_client()
        client.post("/api/candidates/robin/archive")
        response = client.post("/api/candidates/robin/unarchive")
        assert response.status_code == 200
        assert response.json() == {
            "id": "robin",
            "archived_at": None,
        }
        row = db_session.get(Candidate, "robin")
        assert row.archived_at is None

    def test_unarchive_is_idempotent(self, db_session):
        seed_robin(db_session)
        client = _signed_in_client()
        # Active candidate; unarchive should be a no-op.
        response = client.post("/api/candidates/robin/unarchive")
        assert response.status_code == 200
        assert response.json()["archived_at"] is None


class TestListFiltering:
    """The list endpoint hides archived candidates by default; tests
    lock down the three filter modes (default / active / archived)
    plus the include_archived back-door."""

    def test_default_excludes_archived(self, db_session):
        from app.db.seed import seed_casey
        seed_robin(db_session)
        seed_casey(db_session)
        client = _signed_in_client()

        # Archive Casey; expect the default list to drop him.
        client.post("/api/candidates/casey/archive")

        response = client.get("/api/candidates")
        ids = {c["id"] for c in response.json()["candidates"]}
        assert ids == {"robin"}

    def test_status_archived_only_returns_archived(self, db_session):
        from app.db.seed import seed_casey
        seed_robin(db_session)
        seed_casey(db_session)
        client = _signed_in_client()
        client.post("/api/candidates/casey/archive")

        response = client.get("/api/candidates?status=archived")
        ids = {c["id"] for c in response.json()["candidates"]}
        assert ids == {"casey"}
        casey = response.json()["candidates"][0]
        assert casey["archived_at"] is not None

    def test_include_archived_returns_both(self, db_session):
        from app.db.seed import seed_casey
        seed_robin(db_session)
        seed_casey(db_session)
        client = _signed_in_client()
        client.post("/api/candidates/casey/archive")

        response = client.get(
            "/api/candidates?include_archived=true",
        )
        ids = {c["id"] for c in response.json()["candidates"]}
        assert ids == {"robin", "casey"}

    def test_status_active_excludes_archived_explicitly(self, db_session):
        from app.db.seed import seed_casey
        seed_robin(db_session)
        seed_casey(db_session)
        client = _signed_in_client()
        client.post("/api/candidates/casey/archive")

        response = client.get("/api/candidates?status=active")
        ids = {c["id"] for c in response.json()["candidates"]}
        assert ids == {"robin"}

    def test_unknown_status_returns_400(self, db_session):
        seed_robin(db_session)
        client = _signed_in_client()
        response = client.get("/api/candidates?status=banana")
        assert response.status_code == 400


class TestDelete:
    """Hard-delete is admin-gated and refuses to act on a
    non-archived candidate. Cascade behaviour is locked down so a
    delete actually cleans up everything."""

    def test_non_admin_returns_403(self, db_session):
        seed_robin(db_session)
        client = _signed_in_client()  # researcher, not admin
        client.post("/api/candidates/robin/archive")
        response = client.delete("/api/candidates/robin")
        assert response.status_code == 403

    def test_delete_active_candidate_returns_409(self, db_session):  # noqa: ARG002
        client = _admin_signed_in_client()
        client.post("/api/candidates", json=_create_payload())
        # Not archived → DELETE refuses.
        response = client.delete("/api/candidates/alex-smith")
        assert response.status_code == 409
        assert "Archive first" in response.json()["detail"]

    def test_delete_unknown_candidate_returns_404(self, db_session):  # noqa: ARG002
        client = _admin_signed_in_client()
        response = client.delete("/api/candidates/nobody")
        assert response.status_code == 404

    def test_delete_cascades_matches_runs_feedback(self, db_session):
        from app.db.models import (
            Match,
            MatchFeedback,
            MatchRun,
        )
        seed_robin(db_session)

        # Seed a Match, MatchRun, MatchFeedback for Robin.
        run = MatchRun(candidate_id="robin", mode="advertised")
        db_session.add(run)
        db_session.flush()
        m = Match(
            candidate_id="robin",
            match_type="advertised",
            match_key="https://example.com/role/1",
            charity_name="Test",
            payload_json={"role_title": "Trustee"},
            match_run_id=run.id,
        )
        db_session.add(m)
        db_session.add(MatchFeedback(
            user_email=ADMIN_EMAIL,
            candidate_id="robin",
            charity_number="https://example.com/role/1",
            match_type="advertised",
            rating="up",
        ))
        db_session.commit()

        client = _admin_signed_in_client()
        # Archive first as required.
        client.post("/api/candidates/robin/archive")

        response = client.delete("/api/candidates/robin")
        assert response.status_code == 200
        body = response.json()
        assert body["deleted"] is True
        assert body["cascaded"]["matches"] == 1
        assert body["cascaded"]["match_runs"] == 1
        assert body["cascaded"]["match_feedback"] == 1

        # Everything's gone.
        assert db_session.get(Candidate, "robin") is None
        assert db_session.query(Match).count() == 0
        assert db_session.query(MatchRun).count() == 0
        assert db_session.query(MatchFeedback).count() == 0

    def test_delete_removes_csvs_when_present(
        self, db_session, tmp_path,
    ):
        # Point robin's CSV paths at real files we control via
        # tmp_path, then verify they're removed by the delete cascade.
        seed_robin(db_session)
        candidate = db_session.get(Candidate, "robin")

        unad = tmp_path / "unad.csv"
        adv = tmp_path / "adv.csv"
        unad.write_text("charity_name\nFoo\n")
        adv.write_text("role_title\nBar\n")
        candidate.matches_csv_path = str(unad)
        candidate.advertised_matches_csv_path = str(adv)
        candidate.archived_at = None
        db_session.commit()

        client = _admin_signed_in_client()
        client.post("/api/candidates/robin/archive")
        response = client.delete("/api/candidates/robin")
        assert response.status_code == 200
        assert response.json()["cascaded"]["csvs_removed"] == 2
        assert not unad.exists()
        assert not adv.exists()

    def test_delete_returns_401_without_cookie(self, db_session):  # noqa: ARG002
        fresh = TestClient(app)
        response = fresh.delete("/api/candidates/robin")
        assert response.status_code == 401

    def test_delete_writes_tombstone_and_blocks_re_seed(self, db_session):
        """Regression for 19 May 2026 — deleted Robin reappeared on
        next deploy. Hard delete must write a `do_not_seed` row, and
        a subsequent `seed_robin` must respect that tombstone and
        return None instead of re-inserting.
        """
        from app.db.models import DoNotSeed
        from app.db.seed import seed_robin

        seed_robin(db_session)

        client = _admin_signed_in_client()
        client.post("/api/candidates/robin/archive")
        response = client.delete("/api/candidates/robin")
        assert response.status_code == 200
        assert response.json()["tombstoned"] is True

        # Tombstone row written, attributed to the admin who deleted.
        tombstone = db_session.get(DoNotSeed, "robin")
        assert tombstone is not None
        assert tombstone.deleted_by == ADMIN_EMAIL

        # Re-seed (simulating the next backend boot) must NOT bring
        # Robin back.
        result = seed_robin(db_session)
        assert result is None
        assert db_session.get(Candidate, "robin") is None

    def test_seed_all_skips_tombstoned_candidates(self, db_session):
        """`seed_all` must return only the candidates that actually
        got persisted — tombstoned ones are filtered out so the
        startup log reflects reality.
        """
        from app.db.models import DoNotSeed

        # Pre-tombstone Casey before any seeding happens.
        db_session.add(DoNotSeed(candidate_id="casey", deleted_by=ADMIN_EMAIL))
        db_session.commit()

        results = seed_all(db_session)
        ids = {c.id for c in results}
        assert ids == {"robin"}
        # Casey's row never created.
        assert db_session.get(Candidate, "casey") is None

    def test_delete_then_re_seed_then_delete_is_idempotent(self, db_session):
        """If an admin removes the tombstone to force a re-seed, then
        later deletes the candidate again, the second delete must
        succeed and re-tombstone — never a 500 from a primary-key
        clash on the do_not_seed table.
        """
        from app.db.models import DoNotSeed
        from app.db.seed import seed_robin

        seed_robin(db_session)
        client = _admin_signed_in_client()

        # First delete cycle.
        client.post("/api/candidates/robin/archive")
        first = client.delete("/api/candidates/robin")
        assert first.status_code == 200

        # Admin clears the tombstone manually and re-seeds.
        db_session.delete(db_session.get(DoNotSeed, "robin"))
        db_session.commit()
        seed_robin(db_session)
        assert db_session.get(Candidate, "robin") is not None

        # Second delete cycle — should refresh the tombstone, not 500.
        client.post("/api/candidates/robin/archive")
        second = client.delete("/api/candidates/robin")
        assert second.status_code == 200
        assert db_session.get(DoNotSeed, "robin") is not None
