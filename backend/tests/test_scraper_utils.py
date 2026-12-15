"""
Tests for src/scraper_utils.py — the shared helpers used by every
source scraper. These are the highest-leverage tests in the suite
because a regression here would corrupt every scraper at once.
"""

from scraper_utils import abs_url, clean_text, is_voluntary_role

# ---------------------------------------------------------
# is_voluntary_role
# ---------------------------------------------------------

class TestIsVoluntaryRole:
    """Voluntary/paid heuristic. Errs on the side of keeping ambiguous
    roles — the matcher's other filters cull anything truly off-target."""

    def test_unpaid_is_voluntary(self):
        assert is_voluntary_role("Unpaid role, expenses paid") is True

    def test_voluntary_is_voluntary(self):
        assert is_voluntary_role("Voluntary role") is True

    def test_volunteer_is_voluntary(self):
        assert is_voluntary_role("Volunteer position") is True

    def test_expenses_only_is_voluntary(self):
        assert is_voluntary_role("Expenses only") is True

    def test_pound_amount_is_paid(self):
        assert is_voluntary_role("£25,000 - £30,000 per year") is False

    def test_per_annum_is_paid(self):
        assert is_voluntary_role("25,000 per annum") is False

    def test_salary_keyword_is_paid(self):
        assert is_voluntary_role("Salary: competitive") is False

    def test_up_to_pound_is_paid(self):
        assert is_voluntary_role("Up to £35,000") is False

    def test_empty_kept(self):
        assert is_voluntary_role("") is True

    def test_none_kept(self):
        assert is_voluntary_role(None) is True

    def test_truncated_unpaid_is_voluntary(self):
        # Listing cards often truncate text; "Unpaid role, expenses pai"
        # (truncated mid-word) should still classify as voluntary.
        assert is_voluntary_role("Unpaid role, expenses pai") is True


# ---------------------------------------------------------
# clean_text
# ---------------------------------------------------------

class TestCleanText:
    def test_collapses_whitespace(self):
        assert clean_text("  Hello   World  ") == "Hello World"

    def test_strips_trailing_ellipsis(self):
        assert clean_text("Hello world…") == "Hello world"

    def test_strips_trailing_dot(self):
        assert clean_text("Hello world.") == "Hello world"

    def test_strips_trailing_comma(self):
        assert clean_text("Hello world,") == "Hello world"

    def test_returns_none_for_empty(self):
        assert clean_text("") is None

    def test_returns_none_for_whitespace_only(self):
        assert clean_text("   \n\t  ") is None

    def test_returns_none_for_none(self):
        assert clean_text(None) is None

    def test_preserves_internal_punctuation(self):
        assert clean_text("Hello, world! How are you?") == "Hello, world! How are you?"


# ---------------------------------------------------------
# abs_url
# ---------------------------------------------------------

class TestAbsUrl:
    def test_already_absolute_returned_as_is(self):
        assert abs_url("https://example.org/foo", "https://other.com") == "https://example.org/foo"

    def test_relative_path_prepended(self):
        assert abs_url("/foo", "https://example.org") == "https://example.org/foo"

    def test_strips_trailing_slash_in_base(self):
        assert abs_url("/foo", "https://example.org/") == "https://example.org/foo"

    def test_empty_returns_none(self):
        assert abs_url("", "https://example.org") is None

    def test_none_returns_none(self):
        assert abs_url(None, "https://example.org") is None

    def test_mailto_returns_none(self):
        assert abs_url("mailto:test@example.org", "https://example.org") is None

    def test_javascript_returns_none(self):
        assert abs_url("javascript:void(0)", "https://example.org") is None

    def test_fragment_only_returns_none(self):
        # We don't follow #fragment-only links in scrapers.
        assert abs_url("#top", "https://example.org") is None
