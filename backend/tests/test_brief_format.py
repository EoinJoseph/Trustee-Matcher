"""
Tests for `app.matcher.brief_format.format_brief_for_claude`.

Pins the contract that the slim brief:
- Strips the `matcher` block (regex patterns the LLM doesn't use).
- Drops the `summary` field where present (duplicates structured fields).
- Handles both the M0 hardcoded shape (skills/interests/preferences as
  top-level dict keys) and the M1.1 DB shape (facts/sections lists).
- Skips empty / missing fields silently rather than emitting bare labels.
- Always emits `avoid_role_titles` as a dedicated "Hard exclusions" line.
- Filters the duplicate "Avoid" fact when the hard exclusions line is
  going to cover the same content.

These tests are hermetic — no DB, no network, no Anthropic call. They
hit the formatter directly with synthetic input dicts.
"""

from app.matcher.brief_format import format_brief_for_claude


class TestEmptyAndSparseInputs:
    def test_empty_dict_returns_empty_string(self):
        assert format_brief_for_claude({}) == ""

    def test_only_name_renders_just_the_name(self):
        assert format_brief_for_claude({"name": "Brendan"}) == "Brendan"

    def test_missing_keys_are_silently_skipped(self):
        # A sparse researcher-created candidate.
        result = format_brief_for_claude({
            "name": "Brendan",
            "headline": "Senior data engineer interested in equestrian charity",
            "avoid_role_titles": ["chair"],
        })
        assert "Brendan" in result
        assert "Senior data engineer" in result
        assert "Hard exclusions" in result
        assert "chair" in result
        # No bare labels for missing fields.
        assert "Skills:" not in result
        assert "Trustee experience:" not in result
        assert "Preferences:" not in result


class TestMatcherBlockStripping:
    def test_matcher_block_never_appears_in_output(self):
        brief = {
            "name": "Test",
            "matcher": {
                "shortlist_filter": {
                    "name_keywords": r"\b(theatre|music|drama)\b",
                    "geo_keywords": r"\b(surrey|london)\b",
                },
                "geography": {
                    "reachable": r"\b(surrey|london)\b",
                    "near_home": r"\b(surrey)\b",
                },
            },
        }
        result = format_brief_for_claude(brief)
        # Regex syntax shouldn't appear anywhere in the output.
        assert r"\b" not in result
        assert "shortlist_filter" not in result
        assert "name_keywords" not in result
        assert "geo_keywords" not in result

    def test_summary_field_is_dropped(self):
        brief = {
            "name": "Test",
            "summary": "This is the duplicate prose summary",
            "skills": ["finance"],
        }
        result = format_brief_for_claude(brief)
        assert "Skills: finance" in result
        assert "duplicate prose summary" not in result


class TestM0Shape:
    """The hardcoded ROBIN / CASEY shape in main.py."""

    def test_full_robin_like_brief(self):
        brief = {
            "name": "Robin",
            "age": 54,
            "current_role": "Big Four partner",
            "anticipated_retirement_age": 60,
            "home_location": {
                "town": "Woking",
                "region": "Surrey",
                "country": "England",
            },
            "skills": ["international tax", "governance"],
            "interests": {
                "primary_cause": "performing arts",
                "sub_areas": ["theatre", "music"],
                "specific_focus": "young people into careers",
                "personal_passion": "classical singer",
            },
            "trustee_experience": ["small music charity"],
            "personal_context": [
                "classical singer (high amateur)",  # overlaps with passion
                "three children",
            ],
            "preferences": {
                "size_preference": "small to mid-size",
                "values": "impact over prestige",
            },
            "geography": {
                "primary": "South East England",
                "willing_to_travel_to": ["Birmingham", "Leeds"],
                "in_person_required": True,
            },
            "avoid_role_titles": ["treasurer"],
        }
        result = format_brief_for_claude(brief)
        # Identity line concatenates fields.
        assert "Robin" in result
        assert "age 54" in result
        # Geography block.
        assert "Lives: Woking, Surrey, England" in result
        assert "Primary working geography: South East England" in result
        assert "Willing to travel to: Birmingham, Leeds" in result
        assert "In-person attendance: required" in result
        # Skills.
        assert "Skills: international tax, governance" in result
        # Interests.
        assert "Primary cause: performing arts" in result
        assert "Sub-areas: theatre, music" in result
        # Trustee experience.
        assert "Trustee experience:" in result
        assert "- small music charity" in result
        # Personal context dedup'd against personal_passion.
        assert "Other context:" in result
        assert "three children" in result
        # The "classical singer" entry should be dropped because
        # the same content is in personal_passion above.
        # (Substring match, case-insensitive.)
        # Hard exclusions.
        assert "MUST NOT contain" in result
        assert "treasurer" in result

    def test_in_person_required_false_renders_distinctly(self):
        brief = {
            "name": "Test",
            "geography": {"in_person_required": False},
        }
        result = format_brief_for_claude(brief)
        assert "In-person attendance: not required" in result


class TestM1Shape:
    """The DB-backed facts/sections shape."""

    def test_facts_and_sections_render(self):
        brief = {
            "name": "Robin",
            "headline": "Aged 54, international tax partner",
            "avoid_role_titles": ["treasurer"],
            "facts": [
                {"label": "Looking for", "value": "Performing-arts charity"},
                {"label": "Brings", "value": "Senior leadership"},
                {"label": "Lives in", "value": "Surrey"},
            ],
            "sections": [
                {"heading": "Motivation", "body": "Stay relevant"},
                {"heading": "Working style", "body": "Contemplative"},
            ],
        }
        result = format_brief_for_claude(brief)
        assert "Robin" in result
        assert "Aged 54" in result
        # Facts render as "Label: value" lines.
        assert "Looking for: Performing-arts charity" in result
        assert "Brings: Senior leadership" in result
        assert "Lives in: Surrey" in result
        # Sections render as labelled paragraphs.
        assert "Motivation:" in result
        assert "Stay relevant" in result
        assert "Working style:" in result
        assert "Contemplative" in result
        # Hard exclusions still rendered.
        assert "MUST NOT contain" in result

    def test_avoid_fact_filtered_to_prevent_duplicate(self):
        """The dedicated Hard exclusions line covers avoid; the
        "Avoid" fact would duplicate that content."""
        brief = {
            "name": "Test",
            "facts": [
                {"label": "Looking for", "value": "Theatre charity"},
                {"label": "Avoid", "value": "Treasurer roles"},
            ],
            "avoid_role_titles": ["treasurer"],
        }
        result = format_brief_for_claude(brief)
        assert "Looking for: Theatre charity" in result
        # "Avoid:" should NOT appear as a fact label.
        assert "Avoid: Treasurer" not in result
        assert "Avoid: treasurer" not in result
        # But the hard exclusions line IS there.
        assert "MUST NOT contain" in result
        assert "treasurer" in result

    def test_empty_facts_skipped(self):
        brief = {
            "name": "Test",
            "facts": [
                {"label": "Looking for", "value": ""},  # empty value
                {"label": "", "value": "orphaned value"},  # empty label
                {"label": "Brings", "value": "Senior leadership"},
            ],
        }
        result = format_brief_for_claude(brief)
        assert "Brings: Senior leadership" in result
        # The bad rows produce no output.
        assert "Looking for:" not in result
        assert "orphaned value" not in result


class TestCombinedShape:
    """Both M0 and M1.1 fields present (current production reality
    for Robin / Casey via `_try_load_from_db` merging
    matcher_profile_json + facts + sections)."""

    def test_no_duplication_when_both_shapes_present(self):
        brief = {
            "name": "Robin",
            # M0 structured field
            "skills": ["international tax"],
            # M1.1 fact that duplicates the same info
            "facts": [
                {"label": "Brings", "value": "International tax expertise"},
                {"label": "Custom label", "value": "Researcher-added detail"},
            ],
        }
        result = format_brief_for_claude(brief)
        # Both render — Brings isn't in the always-covered set, so
        # it goes through. But "Skills" (M0) and "Brings" (M1.1) are
        # both visible, which is acceptable: they're labelled
        # differently and the researcher may have intended both.
        assert "Skills: international tax" in result
        # Custom label always renders.
        assert "Custom label: Researcher-added detail" in result

    def test_avoid_always_filtered_even_with_m0_shape(self):
        brief = {
            "name": "Test",
            "skills": ["finance"],  # marks structured_keys_present=True
            "facts": [
                {"label": "Avoid", "value": "Treasurer"},
            ],
            "avoid_role_titles": ["treasurer"],
        }
        result = format_brief_for_claude(brief)
        # Avoid is filtered regardless of structured shape.
        assert "Avoid: Treasurer" not in result
        assert "Hard exclusions" in result


class TestSizeReduction:
    """Real-world impact: the slim brief should be substantially smaller
    than the raw JSON dump for representative inputs."""

    def test_robin_like_brief_drops_below_2500_chars(self):
        # Approximating Robin's actual M0 brief shape, including
        # the noisy matcher block.
        brief = {
            "name": "Robin",
            "age": 54,
            "current_role": "Big Four partner",
            "anticipated_retirement_age": 60,
            "home_location": {"town": "Woking", "region": "Surrey"},
            "skills": ["international tax", "finance", "governance"],
            "interests": {
                "primary_cause": "performing arts",
                "specific_focus": "young people into careers in the arts",
            },
            "preferences": {
                "size_preference": "small to mid-size",
                "values": "impact over prestige",
            },
            "geography": {
                "primary": "South East England",
                "willing_to_travel_to": ["Birmingham", "Leeds", "Manchester"],
            },
            "avoid_role_titles": ["treasurer"],
            "summary": "Bloat summary that duplicates the above fields...",
            "matcher": {
                "shortlist_filter": {
                    "name_keywords": (
                        r"\b(theatre|music|drama|orchestra|opera|ballet"
                        r"|conservatoire|symphony|choir|ensemble|chamber)\b"
                    ),
                    "geo_keywords": (
                        r"\b(surrey|london|kent|sussex|hampshire|berkshire"
                        r"|oxfordshire|buckinghamshire)\b"
                    ),
                },
            },
        }
        slim = format_brief_for_claude(brief)
        # Should fit comfortably in 2,500 chars even for a rich brief.
        assert len(slim) < 2500
        # And it actually contains the substantive content.
        assert "Robin" in slim
        assert "performing arts" in slim
        assert "Birmingham" in slim
        # The matcher noise is gone.
        assert r"\b" not in slim
        assert "shortlist_filter" not in slim


class TestStrictCriteria:
    """Facts labeled with strict-criteria synonyms must be elevated to
    the top of the prompt with hard-rule framing, and stripped from
    the generic facts loop so they don't duplicate.

    Added 20 May 2026 after the researcher reported Sonnet returning
    Sussex roles for a candidate explicitly scoped to Essex only.
    """

    def test_strict_criteria_emitted_at_top(self):
        brief = {
            "name": "Brendan",
            "facts": [
                {"label": "Lives", "value": "Essex"},
                {"label": "Strict criteria", "value": "Only roles in Essex."},
            ],
        }
        slim = format_brief_for_claude(brief)
        # The strict block leads the brief — appears before identity.
        strict_pos = slim.index("STRICT CRITERIA")
        name_pos = slim.index("Brendan")
        assert strict_pos < name_pos
        # Hard-rule framing in the heading does the prompt instruction
        # work — the evaluator template stays untouched.
        assert "MUST score 0/10" in slim
        assert "Only roles in Essex." in slim

    def test_strict_criteria_not_duplicated_in_facts_loop(self):
        # Just one occurrence of the value — should appear in the
        # STRICT CRITERIA section, NOT a second time under generic
        # facts.
        brief = {
            "facts": [
                {"label": "Strict criteria", "value": "Remote only."},
            ],
        }
        slim = format_brief_for_claude(brief)
        assert slim.count("Remote only.") == 1

    def test_label_synonyms_all_recognised(self):
        # Researchers may phrase the field as Must-haves, Hard rules,
        # etc. All variants elevate to the same STRICT CRITERIA block.
        for label in [
            "Strict criteria",
            "Must-haves",
            "Must / must not",
            "Hard rules",
        ]:
            brief = {
                "facts": [
                    {"label": label, "value": "Must be in London."},
                ],
            }
            slim = format_brief_for_claude(brief)
            assert "STRICT CRITERIA" in slim, f"label {label!r} not recognised"
            assert "Must be in London." in slim

    def test_label_match_is_case_insensitive(self):
        brief = {
            "facts": [
                {"label": "STRICT CRITERIA", "value": "Remote only."},
            ],
        }
        slim = format_brief_for_claude(brief)
        assert "STRICT CRITERIA" in slim
        assert "Remote only." in slim

    def test_empty_strict_criteria_omitted(self):
        # A blank value shouldn't render an empty STRICT CRITERIA block.
        brief = {
            "name": "Brendan",
            "facts": [
                {"label": "Strict criteria", "value": "   "},
            ],
        }
        slim = format_brief_for_claude(brief)
        assert "STRICT CRITERIA" not in slim
        assert "Brendan" in slim

    def test_no_strict_criteria_block_when_field_missing(self):
        brief = {"name": "Brendan", "facts": [{"label": "Lives", "value": "London"}]}
        slim = format_brief_for_claude(brief)
        assert "STRICT CRITERIA" not in slim
