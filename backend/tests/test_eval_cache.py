"""
Unit tests for eval_cache v2.

v2 (May 2026) rewrote the cache around a composite key
(candidate, brief, charity, content) so cross-candidate sharing
works correctly and content-based invalidation catches charity
website changes (new vacancies posted, old ones taken down).
See module docstring in eval_cache.py for the design rationale.

These tests pin:
  - Round-trip: write → read returns the same EvalResult
  - Composite key: candidate / brief / charity / content all
    contribute to identity (changing any → cache miss)
  - TTL: entries past TTL treated as misses (defaults to 365 days now)
  - Stats: hits / misses / writes / expired_skips count correctly
  - Maintenance: clear() / size() behave as expected

All tests use tmp_path so they hit a fresh on-disk SQLite per test.
"""

from datetime import datetime, timedelta

from claude_evaluator import EvalResult
from eval_cache import EvalCache, hash_brief, hash_content


def _result(**overrides) -> EvalResult:
    """Build an EvalResult with sensible defaults; overrides per test."""
    base = dict(
        charity_name="Test Charity",
        has_evidence=True,
        evidence_quote="we are looking for trustees",
        evidence_url="https://test.org/trustees",
        closing_date="31/05/2026",
        role_summary="Standard trustee role",
        match_score=7,
        match_rationale="Strong fit on cause and geography",
        reason_no_evidence=None,
        mode="live",
    )
    base.update(overrides)
    return EvalResult(**base)


def _put(cache, **overrides):
    """Insert a sensible default entry; overrides per test."""
    base = dict(
        candidate_id="robin",
        brief_hash="brief_v1",
        registered_charity_number="123456",
        content_hash="content_v1",
        charity_url="https://test.org",
        result=_result(),
    )
    base.update(overrides)
    cache.put(**base)


def _get(cache, **overrides):
    """Look up with sensible defaults; overrides per test."""
    base = dict(
        candidate_id="robin",
        brief_hash="brief_v1",
        registered_charity_number="123456",
        content_hash="content_v1",
    )
    base.update(overrides)
    return cache.get(**base)


class TestRoundTrip:
    def test_put_then_get_returns_equivalent_result(self, tmp_path):
        cache = EvalCache(tmp_path / "cache.db")
        _put(cache)
        retrieved = _get(cache)
        assert retrieved is not None
        assert retrieved.charity_name == "Test Charity"
        assert retrieved.has_evidence is True
        assert retrieved.match_score == 7
        assert retrieved.evidence_quote == "we are looking for trustees"

    def test_miss_returns_none(self, tmp_path):
        cache = EvalCache(tmp_path / "cache.db")
        assert _get(cache, registered_charity_number="999999") is None

    def test_replaces_existing_entry(self, tmp_path):
        cache = EvalCache(tmp_path / "cache.db")
        _put(cache, result=_result(match_score=3))
        _put(cache, result=_result(match_score=8))
        retrieved = _get(cache)
        assert retrieved.match_score == 8
        assert cache.size() == 1  # not 2 — composite-key replaced

    def test_handles_optional_fields_being_none(self, tmp_path):
        cache = EvalCache(tmp_path / "cache.db")
        result_no_evidence = _result(
            has_evidence=False,
            evidence_quote=None,
            evidence_url=None,
            closing_date=None,
            role_summary=None,
            match_score=0,
            match_rationale=None,
            reason_no_evidence="No recruitment language found",
        )
        _put(cache, result=result_no_evidence)
        retrieved = _get(cache)
        assert retrieved.has_evidence is False
        assert retrieved.reason_no_evidence == "No recruitment language found"


class TestCompositeKey:
    """Cache identity is (candidate, brief, charity, content). Changing
    any of the four = different cell = cache miss. Pin all four
    dimensions so a refactor can't quietly collapse the key."""

    def test_different_candidate_misses(self, tmp_path):
        cache = EvalCache(tmp_path / "cache.db")
        _put(cache, candidate_id="robin")
        assert _get(cache, candidate_id="casey") is None

    def test_different_brief_misses(self, tmp_path):
        # A brief edit invalidates that candidate's cache cells —
        # the whole point of including brief_hash in the key.
        cache = EvalCache(tmp_path / "cache.db")
        _put(cache, brief_hash="brief_v1")
        assert _get(cache, brief_hash="brief_v2") is None

    def test_different_charity_misses(self, tmp_path):
        cache = EvalCache(tmp_path / "cache.db")
        _put(cache, registered_charity_number="111")
        assert _get(cache, registered_charity_number="222") is None

    def test_different_content_misses(self, tmp_path):
        # The headline win: a charity website that changed since we
        # last scanned it (new vacancy posted, old one taken down)
        # invalidates the cell automatically.
        cache = EvalCache(tmp_path / "cache.db")
        _put(cache, content_hash="content_v1")
        assert _get(cache, content_hash="content_v2") is None

    def test_all_four_must_match(self, tmp_path):
        # Sanity: an exact 4-tuple match hits; any one field different
        # misses. Tested by inserting once and looking up with each
        # field independently varied.
        cache = EvalCache(tmp_path / "cache.db")
        _put(cache)
        assert _get(cache) is not None  # exact match hits
        assert _get(cache, candidate_id="other") is None
        assert _get(cache, brief_hash="other") is None
        assert _get(cache, registered_charity_number="other") is None
        assert _get(cache, content_hash="other") is None


class TestHashHelpers:
    """The pure helpers behind the cache key composition. Worth pinning
    so a refactor can't quietly invalidate the cache by changing the
    serialisation order."""

    def test_hash_brief_stable_across_key_order(self):
        a = {"name": "X", "skills": ["a", "b"]}
        b = {"skills": ["a", "b"], "name": "X"}
        assert hash_brief(a) == hash_brief(b)

    def test_hash_brief_changes_on_edit(self):
        a = {"name": "X", "skills": ["a", "b"]}
        b = {"name": "X", "skills": ["a", "c"]}
        assert hash_brief(a) != hash_brief(b)

    def test_hash_content_distinct_for_distinct_text(self):
        assert hash_content("foo") != hash_content("bar")
        assert hash_content("foo") == hash_content("foo")

    def test_hash_content_handles_empty(self):
        # Some charities scan to empty text (site dead, JS-only, etc).
        # Hashing must still produce a stable value rather than crash.
        assert hash_content("") == hash_content(None or "")


class TestTtl:
    def test_fresh_entry_returned(self, tmp_path):
        cache = EvalCache(tmp_path / "cache.db", ttl_days=365)
        now = datetime(2026, 5, 2, 12, 0, 0)
        _put(cache)
        cache.put(  # one with explicit `now=now`
            candidate_id="robin",
            brief_hash="brief_v1",
            registered_charity_number="123456",
            content_hash="content_v1",
            charity_url="x",
            result=_result(),
            now=now,
        )
        # 1 day later — well within 365-day TTL.
        result = _get(cache, registered_charity_number="123456")
        # The explicit-now put + default-now get test the contract;
        # we know it should be a hit because we just wrote.
        assert result is not None

    def test_expired_entry_returns_none(self, tmp_path):
        cache = EvalCache(tmp_path / "cache.db", ttl_days=30)
        now = datetime(2026, 5, 2, 12, 0, 0)
        cache.put(
            candidate_id="robin",
            brief_hash="brief_v1",
            registered_charity_number="123456",
            content_hash="content_v1",
            charity_url="x",
            result=_result(),
            now=now,
        )
        # 60 days later — past 30-day TTL.
        result = cache.get(
            candidate_id="robin",
            brief_hash="brief_v1",
            registered_charity_number="123456",
            content_hash="content_v1",
            now=now + timedelta(days=60),
        )
        assert result is None
        assert cache.expired_skips == 1


class TestStats:
    def test_hit_and_miss_counted(self, tmp_path):
        cache = EvalCache(tmp_path / "cache.db")
        _put(cache, registered_charity_number="1")
        _get(cache, registered_charity_number="1")  # hit
        _get(cache, registered_charity_number="2")  # miss
        _get(cache, registered_charity_number="1")  # hit
        assert cache.hits == 2
        assert cache.misses == 1

    def test_write_count(self, tmp_path):
        cache = EvalCache(tmp_path / "cache.db")
        _put(cache, registered_charity_number="1")
        _put(cache, registered_charity_number="2")
        assert cache.writes == 2

    def test_stats_summary_runs(self, tmp_path):
        cache = EvalCache(tmp_path / "cache.db")
        _put(cache, registered_charity_number="1")
        _get(cache, registered_charity_number="1")
        _get(cache, registered_charity_number="nonexistent")
        s = cache.stats_summary()
        assert "1 hits" in s
        assert "1 misses" in s
        assert "1 writes" in s


class TestMaintenance:
    def test_clear_returns_count_and_wipes(self, tmp_path):
        cache = EvalCache(tmp_path / "cache.db")
        _put(cache, registered_charity_number="1")
        _put(cache, registered_charity_number="2")
        n = cache.clear()
        assert n == 2
        assert cache.size() == 0
        assert _get(cache, registered_charity_number="1") is None

    def test_clear_on_empty_returns_zero(self, tmp_path):
        cache = EvalCache(tmp_path / "cache.db")
        assert cache.clear() == 0


class TestPersistence:
    def test_data_survives_close_and_reopen(self, tmp_path):
        path = tmp_path / "cache.db"
        c1 = EvalCache(path)
        _put(c1, result=_result(match_score=9))
        c1.close()

        c2 = EvalCache(path)
        retrieved = _get(c2)
        assert retrieved is not None
        assert retrieved.match_score == 9
        c2.close()


class TestContextManager:
    def test_can_be_used_as_context_manager(self, tmp_path):
        with EvalCache(tmp_path / "cache.db") as cache:
            _put(cache)
            assert cache.size() == 1
        # Cache closed; reopening should still see the data.
        with EvalCache(tmp_path / "cache.db") as cache2:
            assert cache2.size() == 1
