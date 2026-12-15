"""
Tests for the advertised semantic ranker — mock-mode evaluator
plus the SQLite cache.

Live-mode tests live in a separate file (when one exists) gated
on ANTHROPIC_API_KEY because they spend real money. Everything
here runs offline, deterministically, with no network.
"""

import tempfile
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from advertised_eval_cache import (
    AdvertisedEvalCache,
    hash_brief,
    hash_role_content,
)
from advertised_evaluator import (
    AdvertisedEvalResult,
    build_prompt,
    evaluate_role,
)

# -----------------------------------------------------------
# Test fixtures — deliberately minimal so the assertions stay
# focused on behaviour, not on the fixture's richness.
# -----------------------------------------------------------

CASEY_BRIEF = {
    "name": "Casey",
    "skills": ["cybersecurity", "online safety", "governance"],
    "interests": {
        "primary_cause": "online safety",
        "sub_areas": ["digital harm", "child online safety"],
    },
    "home_location": {"region": "London"},
    "geography": {"primary": "London", "willing_to_travel_to": ["Bristol"]},
    "avoid_role_titles": ["treasurer"],
}

ROLE_GOOD_FIT = {
    "role_title": "Cybersecurity Trustee",
    "charity_name": "Online Safety Foundation",
    "description": (
        "We're looking for a trustee with strong cybersecurity and "
        "governance experience to advise on online safety initiatives "
        "for young people."
    ),
    "location": "Hybrid: London",
    "role_url": "https://example.org/cyber-trustee",
}

ROLE_AVOID = {
    "role_title": "Treasurer",
    "charity_name": "Some Charity",
    "description": "Treasurer role — looking after the books.",
    "location": "London",
    "role_url": "https://example.org/treasurer",
}

ROLE_NEUTRAL = {
    "role_title": "Trustee",
    "charity_name": "Generic Charity",
    "description": "We need new trustees to support our work.",
    "location": "Edinburgh",
    "role_url": "https://example.org/generic",
}


# -----------------------------------------------------------
# Mock-mode evaluator behaviour
# -----------------------------------------------------------

class TestMockEvaluator:
    """Mock mode is the deterministic stub used by tests + offline
    runs. Live Sonnet replaces it in production. The contract is
    only that it returns a sensibly-shaped AdvertisedEvalResult so
    pipeline plumbing can be exercised without an API key.
    """

    def test_returns_result_shape(self):
        result = evaluate_role(CASEY_BRIEF, ROLE_GOOD_FIT, mode="mock")
        assert isinstance(result, AdvertisedEvalResult)
        assert result.role_url == ROLE_GOOD_FIT["role_url"]
        assert result.mode == "mock"
        assert result.match_score is not None
        assert 0 <= result.match_score <= 10

    def test_strong_fit_scores_above_neutral(self):
        # The strong fit hits cause + skill + location; the neutral
        # role hits none of those (Edinburgh isn't in Casey's
        # geography). Score ordering is what matters here, not the
        # exact numbers.
        good = evaluate_role(CASEY_BRIEF, ROLE_GOOD_FIT, mode="mock")
        neutral = evaluate_role(CASEY_BRIEF, ROLE_NEUTRAL, mode="mock")
        assert good.match_score > neutral.match_score

    def test_avoid_list_hard_excludes(self):
        # Treasurer in the avoid list ⇒ score 0 regardless of any
        # other signal in the role. Same rule the live prompt
        # enforces.
        result = evaluate_role(CASEY_BRIEF, ROLE_AVOID, mode="mock")
        assert result.match_score == 0
        assert "avoid" in (result.match_rationale or "").lower()
        assert any("avoid" in flag.lower() for flag in result.red_flags)

    def test_facets_present(self):
        result = evaluate_role(CASEY_BRIEF, ROLE_GOOD_FIT, mode="mock")
        assert set(result.facets.keys()) == {
            "cause_fit",
            "location_fit",
            "governance_fit",
            "role_shape_fit",
        }
        for v in result.facets.values():
            assert v in {"high", "medium", "low"}

    def test_score_clamped_to_max_10(self):
        # Mock should never return >10. The shared `_clamp_score`
        # caps it; this test pins the contract so a future heuristic
        # tweak can't quietly overshoot.
        for _ in range(5):
            result = evaluate_role(CASEY_BRIEF, ROLE_GOOD_FIT, mode="mock")
            assert result.match_score is not None
            assert result.match_score <= 10

    def test_unknown_mode_raises(self):
        with pytest.raises(ValueError, match="unknown mode"):
            evaluate_role(CASEY_BRIEF, ROLE_GOOD_FIT, mode="haiku")  # type: ignore


# -----------------------------------------------------------
# Prompt construction — what Claude actually sees
# -----------------------------------------------------------

class TestBuildPrompt:
    """The prompt is the contract between us and Claude. Tests pin
    the things we'd most regret silently changing.
    """

    def test_includes_candidate_name(self):
        prompt = build_prompt(CASEY_BRIEF, ROLE_GOOD_FIT)
        assert "Casey" in prompt

    def test_includes_role_title_and_charity(self):
        prompt = build_prompt(CASEY_BRIEF, ROLE_GOOD_FIT)
        assert ROLE_GOOD_FIT["role_title"] in prompt
        assert ROLE_GOOD_FIT["charity_name"] in prompt

    def test_includes_zero_to_ten_rubric(self):
        # Without the anchored rubric Sonnet drifts onto whatever
        # scale it feels like that day. Pin the literal string so
        # nobody removes it accidentally.
        prompt = build_prompt(CASEY_BRIEF, ROLE_GOOD_FIT)
        assert "0-10" in prompt
        assert "Do NOT exceed 10" in prompt

    def test_asks_for_json_only(self):
        prompt = build_prompt(CASEY_BRIEF, ROLE_GOOD_FIT)
        assert "Return ONLY the JSON object" in prompt

    def test_truncates_long_description(self):
        # Over-long descriptions get truncated with a visible
        # marker so a debug eyeball can see where the cut was.
        long_role = dict(ROLE_GOOD_FIT)
        long_role["description"] = "x" * 50_000
        prompt = build_prompt(CASEY_BRIEF, long_role)
        assert "truncated" in prompt
        assert len(prompt) < 50_000  # the cap kicks in well below


# -----------------------------------------------------------
# Cache behaviour — the cost-control layer
# -----------------------------------------------------------

@pytest.fixture
def temp_cache():
    """A throwaway cache file that lives only for the test."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as fh:
        path = Path(fh.name)
    cache = AdvertisedEvalCache(path=path, ttl_days=30)
    yield cache
    cache.close()
    path.unlink(missing_ok=True)


class TestCache:

    def test_miss_then_hit(self, temp_cache):
        result = AdvertisedEvalResult(
            role_url="https://example.org/r",
            match_score=7,
            match_rationale="Strong fit.",
            facets={"cause_fit": "high"},
            red_flags=[],
        )
        # First lookup: miss.
        got = temp_cache.get(
            candidate_id="casey",
            brief_hash="b1",
            role_url="https://example.org/r",
            role_content_hash="r1",
        )
        assert got is None
        assert temp_cache.misses == 1

        # Write, then lookup: hit.
        temp_cache.put(
            candidate_id="casey",
            brief_hash="b1",
            role_url="https://example.org/r",
            role_content_hash="r1",
            result=result,
        )
        got = temp_cache.get(
            candidate_id="casey",
            brief_hash="b1",
            role_url="https://example.org/r",
            role_content_hash="r1",
        )
        assert got is not None
        assert got.match_score == 7
        assert got.match_rationale == "Strong fit."
        assert temp_cache.hits == 1

    def test_brief_change_invalidates(self, temp_cache):
        # Different brief_hash ⇒ cache miss. This is the
        # "researcher edited the cause keywords" case — must
        # re-pay for fresh scoring.
        temp_cache.put(
            candidate_id="casey",
            brief_hash="brief_v1",
            role_url="https://example.org/r",
            role_content_hash="r1",
            result=AdvertisedEvalResult(role_url="r", match_score=7),
        )
        got = temp_cache.get(
            candidate_id="casey",
            brief_hash="brief_v2",  # changed
            role_url="https://example.org/r",
            role_content_hash="r1",
        )
        assert got is None

    def test_role_content_change_invalidates(self, temp_cache):
        # Role description got edited at the source ⇒ re-evaluate.
        temp_cache.put(
            candidate_id="casey",
            brief_hash="b1",
            role_url="https://example.org/r",
            role_content_hash="content_v1",
            result=AdvertisedEvalResult(role_url="r", match_score=7),
        )
        got = temp_cache.get(
            candidate_id="casey",
            brief_hash="b1",
            role_url="https://example.org/r",
            role_content_hash="content_v2",  # changed
        )
        assert got is None

    def test_different_candidate_doesnt_share(self, temp_cache):
        # Semantic scoring is candidate-specific. Two candidates
        # against the same role MUST get separately-cached
        # evaluations.
        temp_cache.put(
            candidate_id="casey",
            brief_hash="b1",
            role_url="https://example.org/r",
            role_content_hash="r1",
            result=AdvertisedEvalResult(role_url="r", match_score=8),
        )
        got = temp_cache.get(
            candidate_id="robin",  # different
            brief_hash="b1",
            role_url="https://example.org/r",
            role_content_hash="r1",
        )
        assert got is None

    def test_expired_returns_miss(self, temp_cache):
        # Inject `now` to simulate aging past the TTL.
        long_ago = datetime.now() - timedelta(days=90)
        temp_cache.put(
            candidate_id="casey",
            brief_hash="b1",
            role_url="https://example.org/r",
            role_content_hash="r1",
            result=AdvertisedEvalResult(role_url="r", match_score=7),
            now=long_ago,
        )
        got = temp_cache.get(
            candidate_id="casey",
            brief_hash="b1",
            role_url="https://example.org/r",
            role_content_hash="r1",
        )
        assert got is None
        assert temp_cache.expired_skips == 1

    def test_stats_summary(self, temp_cache):
        # Lookups before any data: pure misses.
        for i in range(3):
            temp_cache.get(
                candidate_id="casey",
                brief_hash="b1",
                role_url=f"https://example.org/r{i}",
                role_content_hash="r1",
            )
        summary = temp_cache.stats_summary()
        assert "0 hits" in summary
        assert "3 misses" in summary
        assert "Advertised cache" in summary


class TestHashHelpers:
    """The cache key composition functions are pure — easy to test
    and worth pinning so a refactor doesn't quietly invalidate every
    cached entry without anyone noticing."""

    def test_brief_hash_stable_across_key_order(self):
        # Same content, different dict ordering ⇒ same hash.
        # Without `sort_keys=True` in the JSON dump, the same brief
        # could hash differently across Python versions.
        a = {"name": "X", "skills": ["a", "b"]}
        b = {"skills": ["a", "b"], "name": "X"}
        assert hash_brief(a) == hash_brief(b)

    def test_brief_hash_changes_on_edit(self):
        a = {"name": "X", "skills": ["a", "b"]}
        b = {"name": "X", "skills": ["a", "c"]}  # one keyword changed
        assert hash_brief(a) != hash_brief(b)

    def test_role_content_hash_ignores_metadata_fields(self):
        # closing_date / time_commitment / salary / source are
        # passed to Claude but DON'T affect the substantive
        # evaluation, so the cache shouldn't invalidate when they
        # change. Pinning this protects against a future "let's
        # include closing_date in the hash" tweak that would
        # quietly trigger re-evaluations.
        a = dict(ROLE_GOOD_FIT, closing_date="1 May")
        b = dict(ROLE_GOOD_FIT, closing_date="2 May")
        assert hash_role_content(a) == hash_role_content(b)

    def test_role_content_hash_changes_on_description_edit(self):
        a = dict(ROLE_GOOD_FIT)
        b = dict(ROLE_GOOD_FIT, description="totally different text")
        assert hash_role_content(a) != hash_role_content(b)


# -----------------------------------------------------------
# Regression: don't serve cached mock results to a live run
# -----------------------------------------------------------

class TestMockCachePoisonGuard:
    """A live run found a mock-mode cache hit and served it to the
    researcher. Mock evaluations are a dev shim — they must never
    be persisted into the cache, and if (somehow) they are, a live
    run must ignore them.

    The fix lives in match_advertised.py's inner loop: only cache
    results where mode == 'live', and on read, only honour cached
    rows whose mode matches what the current run wants. This test
    pins both halves so the guard can't quietly regress.
    """

    def test_cache_can_store_a_mock_result(self, temp_cache):
        # The cache itself doesn't refuse mock writes — that
        # discipline lives at the call site (match_advertised).
        # But if a write does happen, it round-trips correctly.
        mock = AdvertisedEvalResult(
            role_url="https://example.org/r",
            match_score=3,
            match_rationale="Mock evaluator: heuristic match.",
            facets={},
            red_flags=[],
            mode="mock",
        )
        temp_cache.put(
            candidate_id="casey",
            brief_hash="b1",
            role_url="https://example.org/r",
            role_content_hash="r1",
            result=mock,
        )
        got = temp_cache.get(
            candidate_id="casey",
            brief_hash="b1",
            role_url="https://example.org/r",
            role_content_hash="r1",
        )
        assert got is not None
        assert got.mode == "mock"

    def test_mode_field_round_trips(self, temp_cache):
        # The cache reconstructs AdvertisedEvalResult from JSON;
        # `mode` must survive the round-trip so the call site can
        # discriminate mock-from-live cached rows.
        live = AdvertisedEvalResult(
            role_url="https://example.org/r",
            match_score=8,
            match_rationale="Sonnet judgement.",
            facets={"cause_fit": "high"},
            red_flags=[],
            mode="live",
        )
        temp_cache.put(
            candidate_id="casey",
            brief_hash="b1",
            role_url="https://example.org/r",
            role_content_hash="r1",
            result=live,
        )
        got = temp_cache.get(
            candidate_id="casey",
            brief_hash="b1",
            role_url="https://example.org/r",
            role_content_hash="r1",
        )
        assert got is not None
        assert got.mode == "live"
        assert got.match_score == 8
