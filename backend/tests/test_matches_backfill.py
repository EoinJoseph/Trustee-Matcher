"""
Tests for `app.db.matches_backfill` — CSV → DB ingest.

The backfill module is the bridge between the CSV-writing matcher
(still the case until phase 5b lands) and the DB-reading API. Three
properties matter:

1. **It actually ingests** rows from a CSV into the matches table
   with correct field mapping (charity_name, scalar columns,
   payload_json round-trip).
2. **It's idempotent** — re-running it on the same CSV is a no-op
   because of the `(candidate_id, match_type, match_key)` unique
   constraint.
3. **It's tolerant of imperfect rows** — missing identity keys are
   skipped without crashing, weird score / has_evidence values land
   as NULL rather than raising.
"""

from __future__ import annotations

from app.db.matches_backfill import (
    _coerce_bool,
    _coerce_int,
    _ingest_csv_rows,
    _row_identity,
    backfill_all,
    backfill_candidate_csv_if_needed,
)
from app.db.models import Candidate, Match
from app.db.seed import seed_robin  # noqa: I001

# --- coercion helpers ------------------------------------------------

class TestCoerceInt:
    def test_int_string(self):
        assert _coerce_int("8") == 8

    def test_float_string(self):
        # "8.0" comes from pandas' str() of an int score.
        assert _coerce_int("8.0") == 8

    def test_blank_returns_none(self):
        assert _coerce_int("") is None
        assert _coerce_int("   ") is None

    def test_none_returns_none(self):
        assert _coerce_int(None) is None

    def test_garbage_returns_none(self):
        assert _coerce_int("ten") is None


class TestCoerceBool:
    def test_true_variants(self):
        for s in ("True", "true", "TRUE", "yes", "1", "T"):
            assert _coerce_bool(s) is True

    def test_false_variants(self):
        for s in ("False", "false", "no", "0", "F"):
            assert _coerce_bool(s) is False

    def test_blank_returns_none(self):
        assert _coerce_bool("") is None

    def test_garbage_returns_none(self):
        assert _coerce_bool("maybe") is None


# --- identity selection ----------------------------------------------

class TestRowIdentity:
    def test_unadvertised_uses_charity_number(self):
        row = {"registered_charity_number": "1234567", "role_url": "ignored"}
        assert _row_identity(row, "unadvertised") == "1234567"

    def test_advertised_uses_role_url(self):
        row = {
            "registered_charity_number": "ignored",
            "role_url": "https://example.com/role/1",
        }
        assert _row_identity(row, "advertised") == "https://example.com/role/1"

    def test_blank_identity_returns_none(self):
        assert _row_identity({"registered_charity_number": ""}, "unadvertised") is None
        assert _row_identity({"role_url": "  "}, "advertised") is None

    def test_unknown_match_type_returns_none(self):
        assert _row_identity({}, "exec_search") is None


# --- ingest -----------------------------------------------------------

class TestIngestCsvRows:
    def test_ingests_unadvertised_rows(self, db_session):
        seed_robin(db_session)

        rows = [
            {
                "charity_name": "Open Music Charity",
                "registered_charity_number": "1000001",
                "has_evidence": "True",
                "closing_status": "open",
                "match_score": "8",
                "evidence_quote": "Looking for trustees",
            },
            {
                "charity_name": "No Evidence Org",
                "registered_charity_number": "1000002",
                "has_evidence": "False",
                "closing_status": "no date",
                "match_score": "0",
                "reason_no_evidence": "Mission unrelated",
            },
        ]

        inserted = _ingest_csv_rows(db_session, "robin", "unadvertised", rows)
        assert inserted == 2

        # Confirm one round-trips correctly.
        m = db_session.query(Match).filter_by(
            candidate_id="robin",
            match_type="unadvertised",
            match_key="1000001",
        ).one()
        assert m.charity_name == "Open Music Charity"
        assert m.match_score == 8
        assert m.has_evidence is True
        assert m.closing_status == "open"
        # payload_json carries the original CSV-shape dict — frontend
        # consumes this directly.
        assert m.payload_json["evidence_quote"] == "Looking for trustees"

    def test_skip_rows_with_no_identity(self, db_session):
        seed_robin(db_session)
        rows = [
            {"charity_name": "No Number", "registered_charity_number": ""},
            {"charity_name": "Has Number", "registered_charity_number": "1234567"},
        ]
        inserted = _ingest_csv_rows(db_session, "robin", "unadvertised", rows)
        assert inserted == 1

    def test_idempotent_on_rerun(self, db_session):
        """The backfill's whole job is to be safe to call repeatedly.
        Lock that down explicitly: ingest the same rows twice, the
        second call adds zero new rows."""
        seed_robin(db_session)
        rows = [
            {
                "charity_name": "Test",
                "registered_charity_number": "1000001",
                "has_evidence": "True",
                "match_score": "5",
            },
        ]
        first = _ingest_csv_rows(db_session, "robin", "unadvertised", rows)
        second = _ingest_csv_rows(db_session, "robin", "unadvertised", rows)
        assert first == 1
        assert second == 0  # idempotent — unique constraint protects us
        assert db_session.query(Match).count() == 1

    def test_handles_advertised_with_role_url_key(self, db_session):
        seed_robin(db_session)
        rows = [
            {
                "role_title": "Trustee",
                "charity_name": "Sansara Choir",
                "role_url": "https://reachvolunteering.org.uk/opp/1",
                "match_score": "7",
                "match_reasons": "near home",
            },
        ]
        inserted = _ingest_csv_rows(db_session, "robin", "advertised", rows)
        assert inserted == 1
        m = db_session.query(Match).filter_by(match_type="advertised").one()
        assert m.match_key == "https://reachvolunteering.org.uk/opp/1"
        assert m.charity_name == "Sansara Choir"

    def test_advertised_falls_back_to_role_title_when_no_charity_name(
        self, db_session,
    ):
        """Some exec-search firms emit role_title without charity_name
        on the listing card (charity_name comes from detail-page
        enrichment). The Match.charity_name column is NOT NULL, so we
        fall back to role_title to satisfy it rather than dropping
        the row."""
        seed_robin(db_session)
        rows = [
            {
                "role_title": "Chair, Some University Council",
                "role_url": "https://example.com/role/x",
                "match_score": "6",
            },
        ]
        inserted = _ingest_csv_rows(db_session, "robin", "advertised", rows)
        assert inserted == 1
        m = db_session.query(Match).filter_by(match_type="advertised").one()
        assert m.charity_name == "Chair, Some University Council"

    def test_handles_within_batch_duplicates(self, db_session):
        """If a single CSV contains two rows with the same identity
        (happens occasionally when the matcher's de-dup steps drift),
        the ingestor should keep the first and skip the rest within
        the same call rather than 500'ing the unique constraint."""
        seed_robin(db_session)
        rows = [
            {
                "charity_name": "First",
                "registered_charity_number": "1000001",
            },
            {
                "charity_name": "Second (same key)",
                "registered_charity_number": "1000001",
            },
        ]
        inserted = _ingest_csv_rows(db_session, "robin", "unadvertised", rows)
        assert inserted == 1
        m = db_session.query(Match).one()
        assert m.charity_name == "First"


# --- on-demand backfill ----------------------------------------------

class TestBackfillCandidateCsvIfNeeded:
    def test_skips_when_rows_already_exist(self, db_session, tmp_path):
        seed_robin(db_session)

        # Seed one match for robin so the existence check short-circuits.
        db_session.add(Match(
            candidate_id="robin",
            match_type="unadvertised",
            match_key="1000001",
            charity_name="Pre-existing",
            payload_json={"charity_name": "Pre-existing"},
        ))
        db_session.commit()

        # Even if a CSV exists pointing at fresh rows, the backfill
        # should be a no-op because rows already exist.
        fake_csv = tmp_path / "rich.csv"
        fake_csv.write_text(
            "charity_name,registered_charity_number\nNew Org,9999999\n",
        )
        candidate = db_session.get(Candidate, "robin")
        candidate.matches_csv_path = str(fake_csv)
        db_session.commit()

        inserted = backfill_candidate_csv_if_needed(
            db_session, candidate, "unadvertised",
        )
        assert inserted == 0

    def test_ingests_csv_on_first_call(self, db_session, tmp_path):
        seed_robin(db_session)
        fake_csv = tmp_path / "rich.csv"
        fake_csv.write_text(
            "charity_name,registered_charity_number,match_score,has_evidence\n"
            "First,1000001,8,True\n"
            "Second,1000002,5,False\n",
        )
        candidate = db_session.get(Candidate, "robin")
        candidate.matches_csv_path = str(fake_csv)
        db_session.commit()

        inserted = backfill_candidate_csv_if_needed(
            db_session, candidate, "unadvertised",
        )
        assert inserted == 2
        assert db_session.query(Match).count() == 2

    def test_returns_zero_when_no_csv_path_configured(self, db_session):
        seed_robin(db_session)
        candidate = db_session.get(Candidate, "robin")
        # advertised_matches_csv_path is nullable and not seeded by
        # default — exercise the "no path → 0 rows" path explicitly.
        candidate.advertised_matches_csv_path = None
        db_session.commit()

        inserted = backfill_candidate_csv_if_needed(
            db_session, candidate, "advertised",
        )
        assert inserted == 0

    def test_returns_zero_when_csv_file_missing(self, db_session):
        seed_robin(db_session)
        candidate = db_session.get(Candidate, "robin")
        candidate.matches_csv_path = "outputs/_definitely_not_here.csv"
        db_session.commit()

        inserted = backfill_candidate_csv_if_needed(
            db_session, candidate, "unadvertised",
        )
        assert inserted == 0


class TestBackfillAll:
    def test_walks_every_candidate(self, db_session, tmp_path):
        # Two candidates, each with a tiny CSV. backfill_all should
        # ingest both and report rows-per-candidate-per-type.
        rich_csv = tmp_path / "rich.csv"
        rich_csv.write_text(
            "charity_name,registered_charity_number\nA,1111111\n",
        )
        jane_csv = tmp_path / "jane.csv"
        jane_csv.write_text(
            "charity_name,registered_charity_number\nB,2222222\nC,3333333\n",
        )

        db_session.add(Candidate(
            id="robin", name="Robin", headline="x",
            facts_json=[], sections_json=[],
            matches_csv_path=str(rich_csv),
        ))
        db_session.add(Candidate(
            id="jane", name="Jane Doe", headline="y",
            facts_json=[], sections_json=[],
            matches_csv_path=str(jane_csv),
        ))
        db_session.commit()

        report = backfill_all(db_session)
        assert report == {
            "robin": {"unadvertised": 1},
            "jane":   {"unadvertised": 2},
        }
