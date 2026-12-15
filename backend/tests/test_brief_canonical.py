"""
Tests for the canonical-brief hash.

The whole point of this module is to make the cache key stable
across "logically equivalent" saves. So most of the tests are pairs:
two briefs that LOOK different at the JSON level but should produce
the same hash. Plus a small set of negative cases — briefs that
SHOULD invalidate the cache because the meaningful content changed.

Imported as `brief_canonical` rather than `app.matcher.brief_canonical`
because the matcher dir lives on `sys.path` directly (see conftest.py),
matching how the matcher modules import each other.
"""

from brief_canonical import canonical_brief, hash_brief

# ---------------------------------------------------------------------
# Same hash — these are the cases that used to invalidate the cache
# and shouldn't anymore.
# ---------------------------------------------------------------------


class TestSameHash:
    """Briefs that should hash identically."""

    def test_identical_briefs(self):
        """Sanity: the same dict twice produces the same hash."""
        brief = {"name": "John", "headline": "Consulting partner"}
        assert hash_brief(brief) == hash_brief(brief)

    def test_trailing_whitespace_stripped(self):
        """Researcher copy/pasted a value with a stray space."""
        a = {"name": "John", "headline": "Consulting partner"}
        b = {"name": "John  ", "headline": "Consulting partner "}
        assert hash_brief(a) == hash_brief(b)

    def test_leading_whitespace_stripped(self):
        a = {"headline": "Hello"}
        b = {"headline": "  Hello"}
        assert hash_brief(a) == hash_brief(b)

    def test_empty_string_equivalent_to_missing(self):
        """The API serialises an unset optional field as `""` in some
        paths and omits it entirely in others. Both mean "absent"."""
        a = {"name": "John", "avoid": ""}
        b = {"name": "John"}
        assert hash_brief(a) == hash_brief(b)

    def test_empty_string_equivalent_to_null(self):
        a = {"name": "John", "avoid": ""}
        b = {"name": "John", "avoid": None}
        assert hash_brief(a) == hash_brief(b)

    def test_null_equivalent_to_missing(self):
        a = {"name": "John", "avoid": None}
        b = {"name": "John"}
        assert hash_brief(a) == hash_brief(b)

    def test_keyword_list_order(self):
        """A UI tweak that reorders the keyword list (or a researcher
        rephrasing the comma order) shouldn't invalidate the cache —
        the matcher's regex is order-insensitive, Sonnet treats the
        list as a bag of terms."""
        a = {"primary_cause_keywords": ["theatre", "music", "dance"]}
        b = {"primary_cause_keywords": ["dance", "music", "theatre"]}
        assert hash_brief(a) == hash_brief(b)

    def test_top_level_key_order(self):
        """JSON dict insertion order shouldn't matter — already
        handled by sort_keys=True, pinned here so a refactor can't
        regress it."""
        a = {"name": "John", "headline": "X"}
        b = {"headline": "X", "name": "John"}
        assert hash_brief(a) == hash_brief(b)

    def test_metadata_fields_ignored(self):
        """`updated_at`, `id`, etc. change on every save without
        changing meaning. They must not contribute to the hash."""
        a = {"name": "John", "updated_at": "2026-05-11T20:00:00Z"}
        b = {"name": "John", "updated_at": "2026-05-12T03:14:15Z"}
        assert hash_brief(a) == hash_brief(b)

    def test_metadata_fields_nested(self):
        """Metadata fields are stripped wherever they appear, not
        just at the top level."""
        a = {"facts": [{"label": "Lives", "value": "Surrey", "id": 1}]}
        b = {"facts": [{"label": "Lives", "value": "Surrey", "id": 2}]}
        assert hash_brief(a) == hash_brief(b)

    def test_empty_list_equivalent_to_missing(self):
        a = {"name": "John", "skills": []}
        b = {"name": "John"}
        assert hash_brief(a) == hash_brief(b)

    def test_empty_dict_equivalent_to_missing(self):
        a = {"name": "John", "geography": {}}
        b = {"name": "John"}
        assert hash_brief(a) == hash_brief(b)

    def test_realistic_save_without_changes(self):
        """End-to-end: the original concern. Two consecutive saves
        of the same brief through the edit form should hash the
        same, even when the round-trip introduces cosmetic noise.
        """
        before_save = {
            "name": "Robin",
            "headline": "Big Four tax partner planning a phased retirement.",
            "facts": [
                {"label": "Looking for", "value": "Performing-arts trustee"},
                {"label": "Lives in", "value": "Surrey"},
            ],
            "primary_cause_keywords": ["theatre", "music", "dance"],
        }
        after_round_trip = {
            "name": "Robin",
            "headline": "Big Four tax partner planning a phased retirement.",
            "facts": [
                # API stripped + lowercased nothing, but added trailing
                # whitespace on serialisation.
                {"label": "Looking for", "value": "Performing-arts trustee "},
                {"label": "Lives in", "value": "Surrey"},
            ],
            # Reordered alphabetically by some helper on save.
            "primary_cause_keywords": ["dance", "music", "theatre"],
            # Backend added an updated_at on this save.
            "updated_at": "2026-05-12T03:14:15Z",
        }
        assert hash_brief(before_save) == hash_brief(after_round_trip)


# ---------------------------------------------------------------------
# Different hash — these MUST still invalidate the cache. The whole
# point of the hash is to catch meaningful change.
# ---------------------------------------------------------------------


class TestDifferentHash:
    """Briefs that should hash differently."""

    def test_name_change(self):
        a = {"name": "John"}
        b = {"name": "Jane"}
        assert hash_brief(a) != hash_brief(b)

    def test_headline_change(self):
        a = {"headline": "Consulting partner"}
        b = {"headline": "Consulting director"}
        assert hash_brief(a) != hash_brief(b)

    def test_keyword_added(self):
        """Adding a cause should invalidate — Sonnet would now see
        a different brief and might score charities differently."""
        a = {"primary_cause_keywords": ["theatre"]}
        b = {"primary_cause_keywords": ["theatre", "music"]}
        assert hash_brief(a) != hash_brief(b)

    def test_keyword_removed(self):
        a = {"primary_cause_keywords": ["theatre", "music"]}
        b = {"primary_cause_keywords": ["theatre"]}
        assert hash_brief(a) != hash_brief(b)

    def test_fact_value_changed(self):
        a = {"facts": [{"label": "Lives", "value": "Surrey"}]}
        b = {"facts": [{"label": "Lives", "value": "London"}]}
        assert hash_brief(a) != hash_brief(b)

    def test_section_body_changed(self):
        """Narrative section body change must invalidate — Sonnet
        reads the body."""
        a = {"sections": [{"heading": "Motivation", "body": "Wants to give back."}]}
        b = {"sections": [{"heading": "Motivation", "body": "Wants impact."}]}
        assert hash_brief(a) != hash_brief(b)

    def test_case_change_in_value(self):
        """Decision: case differences DO invalidate the cache. This
        is conservative — case can carry meaning (e.g. "RNLI" vs
        "rnli" in a charity name) — and the form typically
        lowercases on submission anyway, so case-only differences
        shouldn't appear in practice."""
        a = {"facts": [{"label": "Lives", "value": "Surrey"}]}
        b = {"facts": [{"label": "Lives", "value": "surrey"}]}
        assert hash_brief(a) != hash_brief(b)


# ---------------------------------------------------------------------
# Canonical form (smaller surface, but worth pinning the shape)
# ---------------------------------------------------------------------


class TestCanonicalShape:
    """Spot-checks on the canonical dict that hash_brief consumes."""

    def test_empty_strings_dropped(self):
        out = canonical_brief({"a": "x", "b": "", "c": "   "})
        assert out == {"a": "x"}

    def test_nested_empty_collapsed(self):
        """Nested dict that contains only empty values collapses to
        absent, not to `{}` — keeps the canonical form maximally
        compact."""
        out = canonical_brief({"a": "x", "nested": {"b": "", "c": None}})
        assert out == {"a": "x"}

    def test_list_of_strings_sorted(self):
        out = canonical_brief({"k": ["c", "a", "b"]})
        assert out == {"k": ["a", "b", "c"]}

    def test_list_of_dicts_preserves_order(self):
        """Facts and sections have a researcher-chosen order that we
        preserve. Sorting would technically be safe (Sonnet treats
        dicts as bags) but the current form writes them in a stable
        order so this isn't a source of churn — preserving the
        order keeps the canonical form intuitive to read in debug."""
        facts = [
            {"label": "Looking for", "value": "X"},
            {"label": "Lives in", "value": "Y"},
        ]
        out = canonical_brief({"facts": facts})
        assert out == {"facts": facts}

    def test_metadata_keys_stripped_at_top_level(self):
        out = canonical_brief({"name": "John", "id": 7, "updated_at": "t"})
        assert out == {"name": "John"}

    def test_metadata_keys_stripped_in_nested_dict(self):
        out = canonical_brief({
            "facts": [{"label": "Lives", "value": "Surrey", "id": 99}],
        })
        # The id inside the fact dict is gone; everything else stays.
        assert out == {"facts": [{"label": "Lives", "value": "Surrey"}]}

    def test_none_input(self):
        """Tolerant of None / non-dict — should not crash, should
        produce a stable hash."""
        assert canonical_brief(None) == {}
        # And hash_brief on None doesn't blow up either.
        assert isinstance(hash_brief(None), str)
        assert len(hash_brief(None)) == 40  # SHA-1 hex length

    def test_booleans_preserved(self):
        """Bool must round-trip as bool, not int — `isinstance(True, int)`
        is True in Python so this is easy to get wrong in the normaliser."""
        out = canonical_brief({"flag": True, "off": False})
        assert out == {"flag": True, "off": False}
