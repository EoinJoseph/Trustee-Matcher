"""
Candidate brief → Sonnet-readable prose formatter.

Strips the matcher block (regex patterns the LLM doesn't use), drops
duplicate fields, and reformats from JSON to labelled prose for ~70%
token reduction on the brief portion of every Sonnet call.

See task #121 in the task list for the full design rationale and the
accuracy guardrail (Casey's full-Sonnet validation baseline).
"""
from __future__ import annotations

from typing import Any


def _as_list(value: Any) -> list:
    """Coerce missing-or-scalar-or-list into a list."""
    if value is None:
        return []
    if isinstance(value, list):
        return [v for v in value if v is not None]
    return [value]


def _join_nonempty(items: list, sep: str = ", ") -> str:
    return sep.join(str(x) for x in items if x)


def _dedup_keep_order(items: list[str]) -> list[str]:
    """Case-insensitive de-dup preserving first-seen order."""
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        key = (str(item) or "").strip().lower()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


# Labels that get elevated to a STRICT CRITERIA section at the top
# of the prompt rather than appearing as a generic fact. Researcher-
# friendly synonyms all map to the same hard-rule treatment so a
# researcher's natural phrasing in the form ("Must-haves", "Strict
# criteria") doesn't accidentally bury the constraint inside the
# generic facts list.
_STRICT_CRITERIA_LABELS = {
    "strict criteria",
    "must / must not",
    "must-haves",
    "must haves",
    "hard rules",
    "researcher requirements",
}


def _extract_strict_criteria(facts: list) -> str:
    """Pull the first non-empty fact whose label matches one of the
    strict-criteria synonyms. Returns the value verbatim, or "" if
    no such fact exists.
    """
    for fact in facts:
        if not isinstance(fact, dict):
            continue
        label = (fact.get("label") or "").strip().lower()
        value = (fact.get("value") or "").strip()
        if label in _STRICT_CRITERIA_LABELS and value:
            return value
    return ""


def format_brief_for_claude(brief: dict) -> str:
    """Render the candidate brief as compact prose for the Sonnet prompt.

    Handles both the M0 hardcoded shape (skills, interests, preferences
    as top-level dict keys) and the M1.1 DB shape (facts/sections
    lists). Researcher-created candidates and migrated built-ins can
    have either or both — this function emits prose only for whichever
    fields are populated.

    Always stripped from the prompt:
    - `matcher.*`  → regex patterns for the Python pre-filter; Sonnet
                     never needs them.
    - `summary`    → duplicates the structured fields.

    Researcher-supplied STRICT CRITERIA (a fact labeled "Strict
    criteria" or one of its synonyms) is elevated to the very top
    of the brief with explicit hard-rule framing so Sonnet treats
    it as non-negotiable. Without this elevation, the constraint
    would sit mid-prompt as a generic fact and risk being treated
    as soft preference. Added 20 May 2026 after the researcher
    flagged Sonnet returning Sussex roles for an Essex-only
    candidate (cause: travel keywords overlapped but no hard
    location floor was specified anywhere Sonnet saw).
    """
    parts: list[str] = []

    # ---- Strict criteria (researcher-imposed hard rules) ----
    # Emit FIRST so it's the first thing Sonnet reads in the brief.
    # The "score 0 if violated" framing is explicit so we don't have
    # to touch the evaluator prompt template — the section heading
    # carries the instruction.
    strict = _extract_strict_criteria(_as_list(brief.get("facts")))
    if strict:
        parts.append(
            "STRICT CRITERIA — researcher-imposed hard rules. "
            "A role that violates any of these MUST score 0/10 with "
            "a brief explanation in the rationale of which rule it "
            "violates. Do not score partial credit:\n"
            f"{strict}"
        )

    # ---- Identity header ----
    name = (brief.get("name") or "").strip()
    age = brief.get("age")
    current_role = (brief.get("current_role") or "").strip()
    retire = brief.get("anticipated_retirement_age")

    header_bits: list[str] = []
    if name:
        header_bits.append(name)
    if age:
        header_bits.append(f"age {age}")
    if current_role:
        header_bits.append(current_role)
    if retire:
        header_bits.append(f"anticipated retirement at {retire}")
    if header_bits:
        parts.append(_join_nonempty(header_bits, sep="; "))

    headline = (brief.get("headline") or "").strip()
    if headline:
        parts.append(headline)

    # ---- Geography ----
    home = brief.get("home_location") or {}
    home_str = _join_nonempty(
        [home.get("town"), home.get("region"), home.get("country")],
        sep=", ",
    )
    geography = brief.get("geography") or {}
    geo_primary = geography.get("primary")
    travel = _as_list(geography.get("willing_to_travel_to"))
    in_person = geography.get("in_person_required")
    travel_rationale = geography.get("travel_rationale")

    geo_lines: list[str] = []
    if home_str:
        geo_lines.append(f"Lives: {home_str}")
    if geo_primary:
        geo_lines.append(f"Primary working geography: {geo_primary}")
    if travel:
        geo_lines.append(f"Willing to travel to: {_join_nonempty(travel)}")
    if in_person is True:
        geo_lines.append("In-person attendance: required")
    elif in_person is False:
        geo_lines.append("In-person attendance: not required")
    if travel_rationale:
        geo_lines.append(f"Travel rationale: {travel_rationale}")
    if geo_lines:
        parts.append("\n".join(geo_lines))

    # ---- Skills (M0 shape) ----
    skills = _as_list(brief.get("skills"))
    if skills:
        parts.append(f"Skills: {_join_nonempty(skills)}")

    # ---- Interests / causes (M0 shape) ----
    interests = brief.get("interests") or {}
    interest_lines: list[str] = []
    if interests.get("primary_cause"):
        interest_lines.append(f"Primary cause: {interests['primary_cause']}")
    sub_areas = _as_list(interests.get("sub_areas"))
    if sub_areas:
        interest_lines.append(f"Sub-areas: {_join_nonempty(sub_areas)}")
    if interests.get("specific_focus"):
        interest_lines.append(f"Specific focus: {interests['specific_focus']}")
    personal_passion = interests.get("personal_passion") or ""
    if personal_passion:
        interest_lines.append(f"Personal passion: {personal_passion}")
    if interest_lines:
        parts.append("\n".join(interest_lines))

    # ---- Trustee experience ----
    trustee_xp = _as_list(brief.get("trustee_experience"))
    if trustee_xp:
        bullets = ["Trustee experience:"]
        for item in trustee_xp:
            bullets.append(f"- {item}")
        parts.append("\n".join(bullets))

    # ---- Personal context (deduped vs personal_passion) ----
    personal_context = _as_list(brief.get("personal_context"))
    if personal_passion:
        passion_lower = str(personal_passion).lower()
        personal_context = [
            item for item in personal_context
            if str(item).strip().lower() not in passion_lower
        ]
    personal_context = _dedup_keep_order(personal_context)
    if personal_context:
        bullets = ["Other context:"]
        for item in personal_context:
            bullets.append(f"- {item}")
        parts.append("\n".join(bullets))

    # ---- Preferences ----
    prefs = brief.get("preferences") or {}
    pref_labels = {
        "size_preference": "Size preference",
        "trajectory": "Trajectory",
        "values": "Values",
        "committee_willingness": "Committee willingness",
        "personality_in_group_settings": "Personality in group settings",
    }
    pref_lines: list[str] = []
    for key, label in pref_labels.items():
        val = prefs.get(key)
        if val:
            pref_lines.append(f"- {label}: {val}")
    known = set(pref_labels.keys())
    for key, val in prefs.items():
        if key in known or not val:
            continue
        readable = key.replace("_", " ").capitalize()
        pref_lines.append(f"- {readable}: {val}")
    if pref_lines:
        parts.append("Preferences:\n" + "\n".join(pref_lines))

    # ---- Narrative sections (M1.1 shape — Motivation, Working style) ----
    section_blocks: list[str] = []
    for section in _as_list(brief.get("sections")):
        if not isinstance(section, dict):
            continue
        heading = (section.get("heading") or "").strip()
        body = (section.get("body") or "").strip()
        if not heading or not body:
            continue
        section_blocks.append(f"{heading}:\n{body}")
    if section_blocks:
        parts.append("\n\n".join(section_blocks))

    # ---- Facts (M1.1 shape) — skip labels already covered above ----
    structured_keys_present = any([
        skills, interests, prefs, trustee_xp, home, geography,
    ])
    covered_labels = {
        "looking for", "interests / causes", "interests/causes",
        "interests", "lives", "lives in", "will travel to",
        "brings", "skills", "avoid",
    }
    # "Avoid" is always covered by the dedicated Hard exclusions
    # line at the bottom; strict-criteria synonyms are already
    # hoisted to the STRICT CRITERIA block at the top. Strip both
    # from the generic facts loop so they don't duplicate.
    always_skip_labels = {"avoid"} | _STRICT_CRITERIA_LABELS
    fact_lines: list[str] = []
    for fact in _as_list(brief.get("facts")):
        if not isinstance(fact, dict):
            continue
        label = (fact.get("label") or "").strip()
        value = (fact.get("value") or "").strip()
        if not label or not value:
            continue
        label_lower = label.lower()
        if label_lower in always_skip_labels:
            continue
        if structured_keys_present and label_lower in covered_labels:
            continue
        fact_lines.append(f"{label}: {value}")
    if fact_lines:
        parts.append("\n".join(fact_lines))

    # ---- Hard exclusions ----
    avoid = _as_list(brief.get("avoid_role_titles"))
    avoid_clean = [str(a).strip() for a in avoid if a and str(a).strip()]
    if avoid_clean:
        parts.append(
            "Hard exclusions — role title MUST NOT contain (case-insensitive): "
            + _join_nonempty(avoid_clean),
        )

    return "\n\n".join(parts)
