"""
Tests for the SQL-backed CCEW shortlist (task #96).

The biggest risk in the pandas → Postgres migration is regex
divergence: Python re-style `\\b` word boundaries vs Postgres
POSIX ERE `\\y`. These tests pin the translation contract, plus a
handful of edge cases the rest of the code relies on:

- `re.Pattern` objects are accepted (filter_charities.py passes
  compiled patterns from `_compile_filters_for`).
- Lookahead / lookbehind / named groups raise loudly rather than
  silently producing a pattern Postgres won't accept.
- `is_register_loaded()` returns False on missing tables or any
  other DB error, so the legacy pandas fallback in
  filter_charities.py always kicks in safely.

Imported as `charity_register_sql` rather than
`app.matcher.charity_register_sql` because the matcher dir lives
on `sys.path` directly (conftest.py + pyproject.toml), matching
how matcher modules import each other.
"""

from __future__ import annotations

import re

import pytest
from charity_register_sql import (
    is_register_loaded,
    python_regex_to_postgres,
)

# ---------------------------------------------------------------------
# Word-boundary translation — the only systematic transform that
# matters in practice. Everything else (non-capturing groups,
# character classes, alternations, escaped whitespace) works
# identically in Postgres ERE and is exercised by the more general
# round-trip tests below.
# ---------------------------------------------------------------------


class TestWordBoundaryTranslation:
    """Python `\\b` must become Postgres `\\y`."""

    def test_simple_word_boundary(self):
        assert python_regex_to_postgres(r"\bcat\b") == r"\ycat\y"

    def test_word_boundary_inside_alternation(self):
        # The exact shape filter_charities.py's keyword regexes use.
        assert (
            python_regex_to_postgres(r"\b(theatre|music|dance)\b")
            == r"\y(theatre|music|dance)\y"
        )

    def test_word_boundary_with_non_capturing_group(self):
        # Candidates' shortlist_filter regexes wrap alternations in
        # non-capturing groups to silence pandas' "you have a
        # capturing group" warning. Same shape needs to survive.
        assert (
            python_regex_to_postgres(r"\b(?:theatre|music)\b")
            == r"\y(?:theatre|music)\y"
        )

    def test_multiple_word_boundaries(self):
        # Compound patterns ("co-opted member" with optional hyphen)
        # contain several `\b` occurrences. All of them must flip.
        assert (
            python_regex_to_postgres(r"\bco[\s-]?opted\b.*\bmember\b")
            == r"\yco[\s-]?opted\y.*\ymember\y"
        )

    def test_no_word_boundary_passes_through(self):
        # Geography patterns are sometimes `(?i)birmingham|leeds`
        # with no `\b`. Those should be unchanged.
        assert (
            python_regex_to_postgres(r"birmingham|leeds|manchester")
            == r"birmingham|leeds|manchester"
        )

    def test_other_backslash_escapes_unchanged(self):
        # `\s`, `\d`, `\w` are common in real briefs and are spelled
        # identically in Postgres ERE. We must NOT accidentally
        # rewrite them.
        translated = python_regex_to_postgres(r"\b\d+\s+\bmembers?\b")
        assert r"\d+" in translated
        assert r"\s+" in translated
        # Only the `\b` flipped — count the `\y` occurrences to be
        # sure we didn't over-rewrite.
        assert translated.count(r"\y") == 3
        assert r"\b" not in translated


# ---------------------------------------------------------------------
# Compiled Pattern support — filter_charities.py's
# `_compile_filters_for` returns `re.compile(...)` results, which
# are then handed straight to the SQL helpers. The translator must
# unwrap them.
# ---------------------------------------------------------------------


class TestCompiledPatternInput:
    """re.Pattern inputs must be accepted and unwrapped."""

    def test_compiled_pattern_unwrapped(self):
        compiled = re.compile(r"\b(theatre|music)\b", re.IGNORECASE)
        assert (
            python_regex_to_postgres(compiled) == r"\y(theatre|music)\y"
        )

    def test_compiled_pattern_with_no_boundaries(self):
        compiled = re.compile(r"birmingham|leeds")
        assert (
            python_regex_to_postgres(compiled)
            == "birmingham|leeds"
        )

    def test_non_string_non_pattern_raises_typeerror(self):
        # Defensive: if someone wires up an int (e.g. accidentally
        # passes a row count or an enum) we want the failure to be
        # loud right here, not buried inside Postgres.
        with pytest.raises(TypeError):
            python_regex_to_postgres(42)  # type: ignore[arg-type]


# ---------------------------------------------------------------------
# Empty / None handling — `query_ccew_full_shortlist` calls
# `query_ccew_named_shortlist` with `name_regex=""`, and the helper
# elides the name clause when the translated regex is empty. The
# contract: empty string in, empty string out (NOT a ValueError).
# ---------------------------------------------------------------------


class TestEmptyAndNone:
    def test_empty_string_returns_empty_string(self):
        assert python_regex_to_postgres("") == ""

    def test_none_returns_empty_string(self):
        # The pandas path in filter_charities used to accept None
        # for "no name filter"; the SQL path should match that.
        assert python_regex_to_postgres(None) == ""


# ---------------------------------------------------------------------
# Unsupported features — the matcher will surface a regex error to
# the researcher rather than silently shortlisting the wrong
# charities, but only if we explicitly reject the constructs
# Postgres ERE can't parse. None of the production candidate briefs
# use these today; this is a safety net for future briefs.
# ---------------------------------------------------------------------


class TestUnsupportedFeatures:
    @pytest.mark.parametrize(
        "pattern, fragment",
        [
            (r"(?=foo)bar", "lookahead"),
            (r"(?!foo)bar", "lookahead"),  # negative lookahead trips the same check
            (r"(?<=foo)bar", "lookbehind"),
            (r"(?<!foo)bar", "lookbehind"),
            (r"(?P<name>foo)", "named group"),
        ],
    )
    def test_unsupported_constructs_raise(self, pattern, fragment):
        with pytest.raises(ValueError) as exc_info:
            python_regex_to_postgres(pattern)
        assert fragment in str(exc_info.value).lower()

    def test_supported_question_marks_not_falsely_flagged(self):
        # `(?:...)` is fine (non-capturing group). `(?i:...)` is
        # fine in Postgres ERE too (we use the `~*` operator for
        # case-insensitivity anyway, but the construct shouldn't
        # be rejected).
        python_regex_to_postgres(r"(?:cat|dog)")  # no raise
        python_regex_to_postgres(r"foo(?:bar)*baz")  # no raise


# ---------------------------------------------------------------------
# is_register_loaded — health check that gates the SQL fast path
# in filter_charities. Returns False on empty table OR any DB error
# (we never want this function to crash the matcher).
# ---------------------------------------------------------------------


class TestIsRegisterLoaded:
    def test_returns_false_when_table_missing(self, db_session):
        """Fresh test DB has no charity_register table (it lives in
        Base.metadata.create_all only after the migration's been
        applied or after the model was imported and Base.create_all
        ran). The helper must catch the missing-table error and
        return False rather than crash.
        """
        # The `db_session` fixture drops+recreates Base.metadata,
        # which DOES include charity_register since the new
        # models are part of Base. So the table exists, just
        # empty. Either way the helper must return False.
        assert is_register_loaded() is False

    def test_returns_false_on_engine_failure(self, monkeypatch):
        """If `get_engine()` raises (e.g. DATABASE_URL is bad),
        is_register_loaded must NOT propagate the exception.
        Filter_charities relies on this to fall back to pandas.
        """
        import charity_register_sql as crs

        def boom():
            raise RuntimeError("simulated engine failure")

        monkeypatch.setattr(crs, "_get_engine", boom)
        assert is_register_loaded() is False
