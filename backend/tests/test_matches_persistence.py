"""
Tests for `app.db.matches_persistence` — the matcher → DB write path.

The persistence module is what makes "Run Matcher" actually update
the API. Without these tests we'd be flying blind on the most
critical property: that re-running the matcher REPLACES the previous
run's matches in the DB rather than appending to them or leaving
them stale.

Three properties matter:

1. **start_match_run / complete_match_run** correctly create + close
   a `match_runs` row.
2. **replace_matches_for_run** deletes the candidate's existing
   matches for that match_type and inserts fresh ones tagged with
   the new run id, atomically (caller's commit).
3. **persist_match_run_from_csv** ties the above together and
   handles the on-disk CSV path.
"""

from __future__ import annotations

from app.db.matches_persistence import (
    complete_match_run,
    replace_matches_for_run,
    start_match_run,
)
from app.db.models import Match, MatchRun
from app.db.seed import seed_robin


class TestStartMatchRun:
    def test_creates_a_new_run_row(self, db_session):
        seed_robin(db_session)
        run = start_match_run(db_session, "robin", "advertised")
        assert run.id is not None  # flushed
        assert run.candidate_id == "robin"
        assert run.mode == "advertised"
        assert run.started_at is not None
        # Not yet finalised.
        assert run.completed_at is None
        assert run.error is None


class TestCompleteMatchRun:
    def test_marks_completed_with_totals(self, db_session):
        seed_robin(db_session)
        run = start_match_run(db_session, "robin", "unadvertised")
        complete_match_run(
            db_session, run,
            total_charities=488,
            total_evaluated=472,
            total_matched=27,
            api_cost_usd=2.18,
        )
        assert run.completed_at is not None
        assert run.total_charities == 488
        assert run.total_evaluated == 472
        assert run.total_matched == 27
        assert run.api_cost_usd == 2.18
        assert run.error is None

    def test_marks_completed_with_error(self, db_session):
        """When a run dies mid-flight the matcher passes the error
        message; completed_at is still set so we record when it
        died, but totals stay None and `error` carries the
        explanation."""
        seed_robin(db_session)
        run = start_match_run(db_session, "robin", "advertised")
        complete_match_run(db_session, run, error="HTTP 500 from Reach")
        assert run.completed_at is not None
        assert run.error == "HTTP 500 from Reach"
        assert run.total_matched is None


class TestReplaceMatchesForRun:
    def test_deletes_old_inserts_new(self, db_session):
        """The whole point of phase 5b: a fresh matcher run
        REPLACES the candidate's previous matches for that type.
        Lock that down explicitly."""
        seed_robin(db_session)

        # Previous run, 2 matches for robin's unadvertised side.
        prev_run = start_match_run(db_session, "robin", "unadvertised")
        replace_matches_for_run(
            db_session, "robin", "unadvertised",
            rows=[
                {
                    "charity_name": "Stale Org",
                    "registered_charity_number": "1000001",
                    "match_score": "5",
                    "has_evidence": "True",
                },
                {
                    "charity_name": "Stale Two",
                    "registered_charity_number": "1000002",
                    "match_score": "3",
                    "has_evidence": "True",
                },
            ],
            match_run_id=prev_run.id,
        )
        complete_match_run(db_session, prev_run, total_matched=2)
        db_session.commit()

        assert db_session.query(Match).count() == 2

        # New run, 3 different matches. The 2 stale ones must be
        # gone afterwards; the 3 new ones must be tagged with the
        # new run id.
        new_run = start_match_run(db_session, "robin", "unadvertised")
        deleted, inserted = replace_matches_for_run(
            db_session, "robin", "unadvertised",
            rows=[
                {
                    "charity_name": "Fresh A",
                    "registered_charity_number": "2000001",
                    "match_score": "8",
                },
                {
                    "charity_name": "Fresh B",
                    "registered_charity_number": "2000002",
                    "match_score": "7",
                },
                {
                    "charity_name": "Fresh C",
                    "registered_charity_number": "2000003",
                    "match_score": "6",
                },
            ],
            match_run_id=new_run.id,
        )
        complete_match_run(db_session, new_run, total_matched=3)
        db_session.commit()

        assert deleted == 2
        assert inserted == 3
        # Stale rows gone.
        assert db_session.query(Match).filter(
            Match.match_key.in_(["1000001", "1000002"]),
        ).count() == 0
        # Fresh rows present and tagged with the new run.
        fresh = db_session.query(Match).all()
        assert len(fresh) == 3
        assert {m.match_key for m in fresh} == {
            "2000001", "2000002", "2000003",
        }
        for m in fresh:
            assert m.match_run_id == new_run.id

    def test_only_deletes_the_target_match_type(self, db_session):
        """A re-run of the advertised matcher must NOT touch the
        unadvertised rows, and vice versa. They're independent
        per (candidate, match_type)."""
        seed_robin(db_session)

        # Seed one of each type for robin.
        run_a = start_match_run(db_session, "robin", "advertised")
        replace_matches_for_run(
            db_session, "robin", "advertised",
            rows=[{
                "role_title": "Trustee",
                "charity_name": "Charity A",
                "role_url": "https://example.com/role/1",
            }],
            match_run_id=run_a.id,
        )
        run_u = start_match_run(db_session, "robin", "unadvertised")
        replace_matches_for_run(
            db_session, "robin", "unadvertised",
            rows=[{
                "charity_name": "Charity U",
                "registered_charity_number": "1234567",
            }],
            match_run_id=run_u.id,
        )
        db_session.commit()
        assert db_session.query(Match).count() == 2

        # Re-run advertised only. Unadvertised must survive.
        run_a2 = start_match_run(db_session, "robin", "advertised")
        deleted, inserted = replace_matches_for_run(
            db_session, "robin", "advertised",
            rows=[{
                "role_title": "New Trustee",
                "charity_name": "Charity B",
                "role_url": "https://example.com/role/2",
            }],
            match_run_id=run_a2.id,
        )
        db_session.commit()
        assert deleted == 1
        assert inserted == 1
        # Two rows total: the new advertised and the surviving unadvertised.
        assert db_session.query(Match).count() == 2
        assert db_session.query(Match).filter_by(
            match_type="unadvertised",
        ).one().charity_name == "Charity U"

    def test_only_deletes_the_target_candidate(self, db_session):
        """Re-running matcher for robin must not touch jane's
        rows. Lock that scoping down explicitly — the delete query
        filters by candidate_id."""
        from app.db.models import Candidate

        seed_robin(db_session)
        db_session.add(Candidate(
            id="jane", name="Jane Doe", headline="x",
            facts_json=[], sections_json=[],
            matches_csv_path="outputs/jane_matches.csv",
        ))
        db_session.commit()

        # One match each.
        r1 = start_match_run(db_session, "robin", "unadvertised")
        replace_matches_for_run(
            db_session, "robin", "unadvertised",
            rows=[{
                "charity_name": "Robins", "registered_charity_number": "1111111",
            }],
            match_run_id=r1.id,
        )
        r2 = start_match_run(db_session, "jane", "unadvertised")
        replace_matches_for_run(
            db_session, "jane", "unadvertised",
            rows=[{
                "charity_name": "Janes", "registered_charity_number": "2222222",
            }],
            match_run_id=r2.id,
        )
        db_session.commit()
        assert db_session.query(Match).count() == 2

        # Re-run for robin. Jane Doe's row must still be there.
        r3 = start_match_run(db_session, "robin", "unadvertised")
        replace_matches_for_run(
            db_session, "robin", "unadvertised",
            rows=[{
                "charity_name": "Robins Fresh", "registered_charity_number": "3333333",
            }],
            match_run_id=r3.id,
        )
        db_session.commit()

        # Jane Doe survives, robin replaced.
        rows_by_candidate = {
            (m.candidate_id, m.charity_name) for m in db_session.query(Match).all()
        }
        assert rows_by_candidate == {
            ("jane", "Janes"),
            ("robin", "Robins Fresh"),
        }


class TestEndToEnd:
    def test_persist_from_csv_writes_run_and_matches(
        self, db_session, tmp_path, monkeypatch,
    ):
        """`persist_match_run_from_csv` is the matcher's entry point.
        Inject our test session via `get_sessionmaker` and verify
        the full flow: create a run, replace the rows, complete the
        run, all in one transaction visible to subsequent queries.
        """
        seed_robin(db_session)

        csv_path = tmp_path / "robin_matches.csv"
        csv_path.write_text(
            "charity_name,registered_charity_number,match_score,has_evidence\n"
            "Org A,1000001,7,True\n"
            "Org B,1000002,5,True\n",
        )

        # Make persist_match_run_from_csv use the test session
        # rather than opening its own connection to a real DB.
        from contextlib import contextmanager

        @contextmanager
        def _fake_session_ctx():
            yield db_session

        # The function calls SessionLocal() to open a session. Wire
        # SessionLocal -> a callable that returns a wrapper that
        # supports commit/rollback/close on the SAME db_session.
        class _PassThruSession:
            def __init__(self, real):
                self.real = real
            def __getattr__(self, name):
                return getattr(self.real, name)
            def close(self):
                # Don't close — pytest's fixture owns the lifecycle.
                pass
            def commit(self):
                self.real.commit()
            def rollback(self):
                self.real.rollback()

        def _fake_sessionmaker():
            return lambda: _PassThruSession(db_session)

        monkeypatch.setattr(
            "app.db.matches_persistence.get_sessionmaker",
            _fake_sessionmaker,
        )

        from app.db.matches_persistence import persist_match_run_from_csv
        deleted, inserted = persist_match_run_from_csv(
            "robin", "unadvertised", csv_path,
        )
        assert deleted == 0  # nothing pre-existing
        assert inserted == 2

        # Confirm a MatchRun row was created and finalised.
        runs = db_session.query(MatchRun).all()
        assert len(runs) == 1
        run = runs[0]
        assert run.candidate_id == "robin"
        assert run.mode == "unadvertised"
        assert run.completed_at is not None
        assert run.total_matched == 2

        # Confirm Matches were tagged with that run.
        matches = db_session.query(Match).all()
        assert len(matches) == 2
        for m in matches:
            assert m.match_run_id == run.id
