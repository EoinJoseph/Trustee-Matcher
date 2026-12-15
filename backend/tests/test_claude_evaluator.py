"""
Unit tests for claude_evaluator.

Two areas:

- `_parse_claude_json` — Claude's response will *usually* be clean JSON
  because we ask for it explicitly, but real LLMs occasionally wrap
  output in ```json fences or add a polite preamble. These tests pin
  the parser's tolerance to those quirks so a Claude formatting wobble
  doesn't crash the whole matcher run.
- `build_prompt` — the prompt is the contract between us and Claude.
  These tests make sure the candidate profile and scanned text actually
  end up in the final string and that long pages get truncated rather
  than silently blowing the token budget.

No network — these tests never call the API.
"""

import csv
from unittest.mock import patch

import claude_evaluator
import pytest
from claude_evaluator import (
    API_COST_LOG_FIELDS,
    MAX_PROMPT_CONTENT_CHARS,
    _calculate_cost_usd,
    _log_api_call,
    _parse_claude_json,
    build_prompt,
)


class TestParseClaudeJson:
    def test_clean_json_object(self):
        text = '{"has_evidence": true, "match_score": 7}'
        assert _parse_claude_json(text) == {"has_evidence": True, "match_score": 7}

    def test_json_with_leading_whitespace(self):
        text = '   \n\n{"has_evidence": false}\n  '
        assert _parse_claude_json(text) == {"has_evidence": False}

    def test_json_wrapped_in_markdown_fence(self):
        text = '```json\n{"has_evidence": true, "match_score": 8}\n```'
        assert _parse_claude_json(text) == {"has_evidence": True, "match_score": 8}

    def test_json_wrapped_in_bare_fence(self):
        text = '```\n{"role_summary": "Trustee"}\n```'
        assert _parse_claude_json(text) == {"role_summary": "Trustee"}

    def test_json_with_preamble_prose(self):
        text = (
            "Here is the result:\n\n"
            '{"has_evidence": true, "evidence_quote": "we are looking for trustees"}'
        )
        result = _parse_claude_json(text)
        assert result["has_evidence"] is True
        assert "looking for trustees" in result["evidence_quote"]

    def test_no_json_at_all_raises(self):
        with pytest.raises(RuntimeError, match="did not contain a JSON object"):
            _parse_claude_json("I cannot complete this request.")

    def test_malformed_json_raises(self):
        # Open brace, unterminated.
        with pytest.raises(RuntimeError):
            _parse_claude_json("{not valid json at all")


class TestBuildPrompt:
    def _candidate(self):
        # Use field names the slim brief formatter (#121) recognises:
        # `home_location` rather than the legacy `location` key.
        return {
            "name": "Robin",
            "home_location": {"region": "Surrey"},
            "skills": ["tax", "finance"],
        }

    def test_includes_candidate_block(self):
        prompt = build_prompt(self._candidate(), "Test Charity", "Some page text")
        assert "Robin" in prompt
        assert "Surrey" in prompt
        assert "tax" in prompt

    def test_includes_charity_name(self):
        prompt = build_prompt(self._candidate(), "Test Charity", "Some page text")
        assert "Test Charity" in prompt

    def test_includes_scanned_text(self):
        text = "We are looking for trustees to join our board."
        prompt = build_prompt(self._candidate(), "Test Charity", text)
        assert text in prompt

    def test_truncates_long_pages(self):
        long_text = "x" * (MAX_PROMPT_CONTENT_CHARS + 1000)
        prompt = build_prompt(self._candidate(), "Test Charity", long_text)
        assert "[... truncated" in prompt
        # The candidate's name + truncation marker should still be present;
        # the prompt must never silently drop content without saying so.
        assert "Robin" in prompt

    def test_short_pages_not_truncated(self):
        text = "Short page about a charity."
        prompt = build_prompt(self._candidate(), "Test Charity", text)
        assert "[... truncated" not in prompt

    def test_asks_for_json_only(self):
        # Critical contract — if this string ever drifts, Claude will
        # start returning prose and our parser will need updating.
        prompt = build_prompt(self._candidate(), "Test Charity", "x")
        assert "Return ONLY the JSON object" in prompt

    def test_candidate_block_rendered_as_prose(self):
        # Task #121 changed the candidate block from a JSON dump to
        # prose. Confirm the prose carries the expected substrings
        # and doesn't leak the matcher block's regex syntax.
        candidate = {
            "name": "Robin",
            "skills": ["tax", "finance"],
            "matcher": {
                "shortlist_filter": {"name_keywords": r"\\b(theatre|music)\\b"},
            },
        }
        prompt = build_prompt(candidate, "Test Charity", "x")
        assert "Robin" in prompt
        assert "Skills: tax, finance" in prompt
        # The regex block must not leak into the prompt.
        assert "shortlist_filter" not in prompt
        assert "name_keywords" not in prompt


class TestCalculateCostUsd:
    def test_sonnet_pricing(self):
        # 1M in / 1M out @ $3 / $15 = $18
        cost = _calculate_cost_usd("claude-sonnet-4-6", 1_000_000, 1_000_000)
        assert cost == pytest.approx(18.0)

    def test_opus_pricing_5x_more_than_sonnet(self):
        sonnet = _calculate_cost_usd("claude-sonnet-4-6", 100_000, 10_000)
        opus = _calculate_cost_usd("claude-opus-4-7", 100_000, 10_000)
        # Opus pricing is exactly 5x Sonnet (15/3 = 5, 75/15 = 5).
        assert opus == pytest.approx(sonnet * 5)

    def test_haiku_cheapest(self):
        sonnet = _calculate_cost_usd("claude-sonnet-4-6", 100_000, 10_000)
        haiku = _calculate_cost_usd("claude-haiku-4-5", 100_000, 10_000)
        assert haiku < sonnet

    def test_unknown_model_returns_zero(self):
        # Must not crash — returns 0 so the call still gets logged.
        assert _calculate_cost_usd("not-a-real-model", 1000, 1000) == 0.0

    def test_zero_tokens_zero_cost(self):
        assert _calculate_cost_usd("claude-sonnet-4-6", 0, 0) == 0.0

    def test_realistic_charity_evaluation(self):
        # Typical charity scan: ~3000 input tokens, ~300 output tokens.
        # Used as a sanity check that the per-call cost is small enough
        # for an M0 pilot to be affordable.
        cost = _calculate_cost_usd("claude-sonnet-4-6", 3_000, 300)
        assert cost < 0.02  # well under 2 cents per charity


class TestLogApiCall:
    def test_writes_one_row_with_header(self, tmp_path):
        log_path = tmp_path / "test_log.csv"
        with patch.object(claude_evaluator, "API_COST_LOG", log_path):
            _log_api_call(
                operation="ping",
                charity_name="(none)",
                model="claude-sonnet-4-6",
                input_tokens=20,
                output_tokens=5,
            )

        assert log_path.exists()
        rows = list(csv.DictReader(log_path.open(encoding="utf-8")))
        assert len(rows) == 1
        assert rows[0]["operation"] == "ping"
        assert rows[0]["model"] == "claude-sonnet-4-6"
        assert rows[0]["input_tokens"] == "20"
        assert rows[0]["output_tokens"] == "5"
        # 20*3 + 5*15 = 60 + 75 = 135, /1M = 0.000135
        assert float(rows[0]["cost_usd"]) == pytest.approx(0.000135)

    def test_appends_subsequent_calls(self, tmp_path):
        log_path = tmp_path / "test_log.csv"
        with patch.object(claude_evaluator, "API_COST_LOG", log_path):
            for i in range(3):
                _log_api_call(
                    operation="evaluate",
                    charity_name=f"Charity {i}",
                    model="claude-sonnet-4-6",
                    input_tokens=1000,
                    output_tokens=100,
                )

        rows = list(csv.DictReader(log_path.open(encoding="utf-8")))
        assert len(rows) == 3
        assert [r["charity_name"] for r in rows] == ["Charity 0", "Charity 1", "Charity 2"]

    def test_returns_cost(self, tmp_path):
        log_path = tmp_path / "test_log.csv"
        with patch.object(claude_evaluator, "API_COST_LOG", log_path):
            cost = _log_api_call(
                operation="evaluate",
                charity_name="Test",
                model="claude-sonnet-4-6",
                input_tokens=1_000_000,
                output_tokens=0,
            )
        assert cost == pytest.approx(3.0)  # $3 per million in for Sonnet

    def test_field_set_matches_constant(self, tmp_path):
        # If we add a field but forget to add it to the writer, this
        # test catches the silent-data-loss case.
        log_path = tmp_path / "test_log.csv"
        with patch.object(claude_evaluator, "API_COST_LOG", log_path):
            _log_api_call(
                operation="evaluate",
                charity_name="Test",
                model="claude-sonnet-4-6",
                input_tokens=10,
                output_tokens=10,
            )
        with log_path.open(encoding="utf-8") as fh:
            header = next(csv.reader(fh))
        assert header == API_COST_LOG_FIELDS


class TestTextMentionsTrusteeRole:
    """Stage 1 of the live cascade — pure-Python text pre-filter."""

    def test_returns_true_for_obvious_trustee_text(self):
        from claude_evaluator import text_mentions_trustee_role
        assert text_mentions_trustee_role(
            "We are recruiting new trustees to join our board."
        )

    def test_returns_true_for_board_member_phrasing(self):
        from claude_evaluator import text_mentions_trustee_role
        assert text_mentions_trustee_role(
            "Looking for a new board member with finance experience."
        )

    def test_returns_true_for_non_executive_director(self):
        from claude_evaluator import text_mentions_trustee_role
        assert text_mentions_trustee_role(
            "Vacancy for a non-executive director on our committee."
        )

    def test_returns_true_for_join_the_board_call_to_action(self):
        from claude_evaluator import text_mentions_trustee_role
        assert text_mentions_trustee_role(
            "Could you join our board? We'd love to hear from you."
        )

    def test_case_insensitive(self):
        from claude_evaluator import text_mentions_trustee_role
        assert text_mentions_trustee_role("OUR TRUSTEES MEET QUARTERLY")

    def test_returns_false_for_text_with_no_trustee_keywords(self):
        from claude_evaluator import text_mentions_trustee_role
        assert not text_mentions_trustee_role(
            "We run weekly choir rehearsals at the community hall."
        )

    def test_returns_false_for_empty_text(self):
        from claude_evaluator import text_mentions_trustee_role
        assert not text_mentions_trustee_role("")

    def test_returns_false_for_none(self):
        from claude_evaluator import text_mentions_trustee_role
        assert not text_mentions_trustee_role(None)


class TestEvaluateCharityCascade:
    """Stage gating in `evaluate_charity` — verify each stage short-
    circuits the next when it should and only the deepest stage
    fires for genuine matches.
    """

    def _scan(self, text: str):
        from website_scanner import CharityScanResult, FetchResult
        return CharityScanResult(
            homepage_url="https://example.org",
            homepage=FetchResult(
                url="https://example.org",
                final_url="https://example.org",
                status_code=200,
                text=text,
                error=None,
            ),
            subpages=[],
        )

    def test_stage1_skips_api_when_no_trustee_text(self):
        from claude_evaluator import evaluate_charity
        # No mocks — if Stage 1 fails to short-circuit, the test
        # would blow up making a real API call.
        scan = self._scan("Welcome to our community choir page. Concerts monthly.")
        result = evaluate_charity(
            {"name": "Robin"}, "Choir", scan, mode="live", cascade=True,
        )
        assert result.has_evidence is False
        assert result.mode == "live (pre-filter)"
        assert "pre-filter" in (result.reason_no_evidence or "").lower()

    def test_stage2_skips_sonnet_when_haiku_says_no(self):
        from claude_evaluator import TriageResult, evaluate_charity
        scan = self._scan(
            "Our trustees are listed below. Annual report attached."
        )
        with patch(
            "claude_evaluator._haiku_triage",
            return_value=TriageResult(
                has_evidence=False,
                reason_no_evidence="historical mention only",
            ),
        ) as mock_haiku, patch(
            "claude_evaluator._live_evaluate"
        ) as mock_sonnet:
            result = evaluate_charity(
                {"name": "Robin"}, "Charity", scan, mode="live", cascade=True,
            )
        mock_haiku.assert_called_once()
        mock_sonnet.assert_not_called()
        assert result.has_evidence is False
        assert result.mode == "live (haiku-triage)"

    def test_stage3_runs_sonnet_when_haiku_confirms(self):
        from claude_evaluator import EvalResult, TriageResult, evaluate_charity
        scan = self._scan("Recruiting new trustees. Apply via email.")
        with patch(
            "claude_evaluator._haiku_triage",
            return_value=TriageResult(
                has_evidence=True,
                evidence_quote="Recruiting new trustees.",
            ),
        ) as mock_haiku, patch(
            "claude_evaluator._live_evaluate",
            return_value=EvalResult(
                charity_name="Charity",
                has_evidence=True,
                evidence_quote="Recruiting new trustees.",
                match_score="9",
                mode="live",
            ),
        ) as mock_sonnet:
            result = evaluate_charity(
                {"name": "Robin"}, "Charity", scan, mode="live", cascade=True,
            )
        mock_haiku.assert_called_once()
        mock_sonnet.assert_called_once()
        assert result.has_evidence is True
        assert result.match_score == "9"

    def test_cascade_disabled_skips_pre_filter_and_triage(self):
        # cascade=False → straight to Sonnet, bypass both early
        # stages. Useful for A/B verification.
        from claude_evaluator import EvalResult, evaluate_charity
        scan = self._scan("Plain text with no trustee mention at all.")
        with patch(
            "claude_evaluator._haiku_triage"
        ) as mock_haiku, patch(
            "claude_evaluator._live_evaluate",
            return_value=EvalResult(
                charity_name="Charity", has_evidence=False, mode="live",
            ),
        ) as mock_sonnet:
            evaluate_charity(
                {"name": "Robin"}, "Charity", scan,
                mode="live", cascade=False,
            )
        mock_haiku.assert_not_called()
        mock_sonnet.assert_called_once()
