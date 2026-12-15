"""
Tests for src/match_advertised.py — the unified matcher.

We test the pure functions here (geography filter, avoid-list,
date parser). Full end-to-end matcher behaviour is exercised by
running the matcher against the saved test CSVs in development;
these tests just ensure the building blocks don't regress.
"""

from datetime import datetime, timedelta

from match_advertised import (
    MAX_SCORE,
    _check_closing_date,
    _is_avoided_title,
    _parse_closing_date,
    _passes_geography,
    _score_role,
)

# ---------------------------------------------------------
# Geography filter
# ---------------------------------------------------------

class TestPassesGeography:
    """Hard filter — the role's location must contain a Robin-reachable
    place keyword OR a fully-remote signal. Hybrid roles in unreachable
    cities are rejected; that's the whole point."""

    def test_london_passes(self):
        assert _passes_geography("Hybrid: London") is True

    def test_surrey_county_passes(self):
        assert _passes_geography("Surrey") is True

    def test_kent_town_maidstone_passes(self):
        assert _passes_geography("Hybrid: Maidstone") is True

    def test_sussex_town_brighton_passes(self):
        assert _passes_geography("Hybrid: Brighton") is True

    def test_birmingham_travel_city_passes(self):
        assert _passes_geography("Hybrid: Birmingham") is True

    def test_edinburgh_travel_city_passes(self):
        assert _passes_geography("Edinburgh") is True

    def test_remote_anywhere_passes(self):
        assert _passes_geography("Remote: Anywhere") is True

    def test_uk_wide_passes(self):
        assert _passes_geography("UK-wide") is True

    def test_norwich_rejected(self):
        assert _passes_geography("Hybrid: Norwich") is False

    def test_cardiff_rejected(self):
        assert _passes_geography("Cardiff") is False

    def test_glasgow_rejected(self):
        # Scotland — only Edinburgh is on his travel list.
        assert _passes_geography("Glasgow") is False

    def test_belfast_rejected(self):
        assert _passes_geography("In person: Belfast") is False

    def test_bristol_hybrid_rejected(self):
        # "Hybrid" alone must not be enough — the place has to be reachable.
        assert _passes_geography("Hybrid: Bristol") is False

    def test_empty_kept(self):
        assert _passes_geography("") is True

    def test_none_kept(self):
        assert _passes_geography(None) is True


# ---------------------------------------------------------
# Avoid-list filter
# ---------------------------------------------------------

class TestIsAvoidedTitle:
    """Per-candidate hard exclusion (e.g. Robin: no Treasurer)."""

    def test_treasurer_in_title_avoided(self):
        assert _is_avoided_title("Trustee Treasurer", ["treasurer"]) == "treasurer"

    def test_treasurer_uppercase_avoided(self):
        # Case-insensitive match.
        assert _is_avoided_title("TREASURER", ["treasurer"]) == "treasurer"

    def test_chair_of_finance_treasurer_avoided(self):
        assert _is_avoided_title("Trustee - Chair of Finance (Treasurer) Role", ["treasurer"]) == "treasurer"

    def test_no_match_returns_none(self):
        assert _is_avoided_title("Trustee", ["treasurer"]) is None

    def test_empty_avoid_list_returns_none(self):
        assert _is_avoided_title("Treasurer", []) is None

    def test_empty_title_returns_none(self):
        assert _is_avoided_title("", ["treasurer"]) is None

    def test_none_title_returns_none(self):
        assert _is_avoided_title(None, ["treasurer"]) is None

    def test_multiple_keywords(self):
        # Avoid list with multiple entries — match either.
        result = _is_avoided_title("Marketing Manager", ["treasurer", "manager"])
        assert result == "manager"


# ---------------------------------------------------------
# Closing-date parser
# ---------------------------------------------------------

class TestParseClosingDate:
    """The date parser handles the formats our scrapers actually emit:
    UK '4 May 2026', NCVO 'Friday, May 15, 2026', Third Sector
    '13/05/2026', and ordinal-suffixed '15th June 2026'."""

    def test_uk_format_with_full_month(self):
        assert _parse_closing_date("4 May 2026") == datetime(2026, 5, 4)

    def test_uk_format_with_abbreviated_month(self):
        assert _parse_closing_date("4 May 2026") == datetime(2026, 5, 4)

    def test_iso_format(self):
        assert _parse_closing_date("2026-05-15") == datetime(2026, 5, 15)

    def test_uk_slash_format(self):
        assert _parse_closing_date("13/05/2026") == datetime(2026, 5, 13)

    def test_ncvo_format_with_day_name(self):
        assert _parse_closing_date("Friday, May 15, 2026") == datetime(2026, 5, 15)

    def test_artsjobs_format_with_day_name(self):
        assert _parse_closing_date("Fri, 29 May 2026") == datetime(2026, 5, 29)

    def test_ordinal_suffix_stripped(self):
        assert _parse_closing_date("15th June 2026") == datetime(2026, 6, 15)

    def test_invalid_returns_none(self):
        assert _parse_closing_date("not a date") is None

    def test_empty_returns_none(self):
        assert _parse_closing_date("") is None

    def test_none_returns_none(self):
        assert _parse_closing_date(None) is None


# ---------------------------------------------------------
# Closing-date check (the full 7-day-floor logic)
# ---------------------------------------------------------

class TestCheckClosingDate:
    """The full 7-day-floor rule: roles closing in <=7 days from today
    are excluded; further-out or unparseable closing dates are kept."""

    def test_far_future_kept(self):
        future = (datetime.now() + timedelta(days=60)).strftime("%d %B %Y")
        passes, _ = _check_closing_date(future)
        assert passes is True

    def test_within_7_days_excluded(self):
        soon = (datetime.now() + timedelta(days=3)).strftime("%d %B %Y")
        passes, reason = _check_closing_date(soon)
        assert passes is False
        assert "excluded" in reason

    def test_unparseable_kept(self):
        # When we can't tell, default to keeping — the researcher will
        # see the role in the output and make their own call.
        passes, reason = _check_closing_date("rolling deadline")
        assert passes is True

    def test_empty_kept(self):
        passes, _ = _check_closing_date("")
        assert passes is True

    def test_none_kept(self):
        passes, _ = _check_closing_date(None)
        assert passes is True


# ---------------------------------------------------------
# Score clamping — shared 0-10 scale across both pipelines
# ---------------------------------------------------------

class TestScoreClamping:
    """The advertised keyword scorer's raw total can stack above 10
    when several of cause + focus + skills + geography fire together
    (Robin's compiled matcher reaches ~12 in the worst case). The
    UI renders one number, and that number has to mean the same
    thing as a Sonnet-scored unadvertised match. This test pins the
    clamp so a future weight tweak can't quietly break the contract.
    """

    def test_raw_total_above_10_clamps_to_10(self):
        # A row that fires every Robin scoring contributor: primary
        # cause (theatre +5), focus area (young people +3), skills
        # (finance/governance, capped at +3), geography near home
        # (London +1) — raw 12, clamped to 10.
        row = {
            "role_title": "Trustee with Finance and Governance Skills",
            "charity_name": "London Theatre for Young People",
            "description": (
                "We are looking for a trustee with strong finance and "
                "risk experience to join our board. The charity exists "
                "to support young people in performing arts and theatre."
            ),
            "location": "London",
        }
        score, _reasons = _score_role(row)
        assert score == MAX_SCORE
        assert MAX_SCORE == 10  # contract: shared scale across pipelines

    def test_zero_score_preserved(self):
        # No keyword fires anywhere — score stays 0, not negative.
        row = {
            "role_title": "Trustee",
            "charity_name": "Generic Charity",
            "description": "A description with no relevant keywords.",
            "location": "",
        }
        score, _reasons = _score_role(row)
        assert score == 0


class TestClaudeScoreClamping:
    """Defensive clamp on Claude's returned match_score. The prompt
    asks for 0-10 but LLMs drift; a 12 surfacing in the UI alongside
    a clamped 10 from the advertised side is exactly the
    "scoring is confusing" inconsistency we're closing.
    """

    def test_clamps_above_10(self):
        from claude_evaluator import _clamp_score
        assert _clamp_score(12) == 10
        assert _clamp_score(99) == 10

    def test_clamps_below_0(self):
        from claude_evaluator import _clamp_score
        assert _clamp_score(-1) == 0
        assert _clamp_score(-99) == 0

    def test_passes_through_in_range(self):
        from claude_evaluator import _clamp_score
        for n in range(0, 11):
            assert _clamp_score(n) == n

    def test_none_stays_none(self):
        from claude_evaluator import _clamp_score
        # Optional[int] downstream — None is the no_evidence path.
        assert _clamp_score(None) is None

    def test_unparseable_returns_none(self):
        from claude_evaluator import _clamp_score
        # A garbled response shouldn't crash — fail safe to None.
        assert _clamp_score("not a number") is None
        assert _clamp_score({}) is None
