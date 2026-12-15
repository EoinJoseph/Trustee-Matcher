"""
One-shot backfill: re-expand every candidate's stored filter
keywords through the new `_expand_keywords` synonym maps.

Why this exists:
    Before 14 May 2026 the unadvertised filter was driven by
    exactly the keywords a researcher typed in the brief-edit
    form — no expansion. After brief consolidation (4 sections
    → 2 sections), researchers entered fewer seed keywords and
    Robin's shortlist collapsed from ~1,385 to 33 charities.

    The proper fix is server-side keyword expansion: a researcher
    types a few obvious seeds ("arts", "young people", "south
    east") and `_build_matcher_profile` auto-expands them via the
    `_NAME_SYNONYMS` / `_GEO_SYNONYMS` maps in
    `backend/app/api/candidates.py`. New candidates and any
    candidate edited after that change benefit automatically.

    But existing candidates have their `matcher_profile_json`
    populated with the OLD (sparse) regex from before expansion
    was added. They need their filter regenerated through the new
    code path so their stored regex widens to match.

What this script does:
    For every candidate in the database:
      1. Parse the stored `shortlist_filter.name_keywords` and
         `geo_keywords` regex strings back into seed keyword
         lists. The regex format is `\\b(?:foo|bar|baz)\\b` where
         each piece is `re.escape(seed).replace(r"\\ ", r"[\\s-]*")`,
         so the reverse is splitting on `|`, replacing `[\\s-]*`
         with a literal space, and `re.sub`-ing the escape
         backslashes off.
      2. Run those seeds through `_expand_keywords` against the
         synonym map.
      3. Re-compile via `_kw_list_to_regex`.
      4. Write the updated `matcher_profile_json` back to the DB.

    Idempotent: re-running the script on already-expanded
    candidates produces the same regex (the synonym map only adds
    keywords; re-running doesn't add duplicates because
    `_expand_keywords` dedups by case-insensitive equality).

Run locally:
    python backend/app/scripts/backfill_expand_keywords.py

Run on Fly:
    fly ssh console --app trustee-matcher-backend \\
      -C "python backend/app/scripts/backfill_expand_keywords.py"

Output: a per-candidate summary (id, old keyword count, new
keyword count) and a final commit count.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

# Anchor sys.path to project root so `from app.X import Y` works.
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent.parent
_BACKEND = _PROJECT_ROOT / "backend"
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from app.api.candidates import (  # noqa: E402
    _expand_keywords_via_llm,
    _kw_list_to_regex,
)
from app.db import get_sessionmaker  # noqa: E402
from app.db.models import Candidate  # noqa: E402

# The stored regex form is `\b(?:piece1|piece2|...)\b`. The empty-
# list sentinel is `$.^` (an impossible match). Either should be
# tolerated — empty-list candidates stay empty.
_GROUP_RE = re.compile(r"^\\b\(\?:(.+?)\)\\b$", re.DOTALL)


def _regex_to_seeds(pattern: str) -> list[str]:
    """Parse `\\b(?:foo|bar|performing[\\s-]*arts)\\b` back to
    `["foo", "bar", "performing arts"]`. Returns [] for the
    empty-pattern sentinel or any unrecognised shape.

    Edge cases the round-trip handles:
      - `[\\s-]*` (inserted for multi-word seeds) → single space.
      - `\\.`, `\\-`, etc. (re.escape output) → unescaped char.
    """
    if not pattern or pattern == r"$.^":
        return []
    m = _GROUP_RE.match(pattern)
    if not m:
        # Doesn't look like our generated shape — could be a
        # hand-edited regex. Don't touch it.
        return []
    body = m.group(1)

    # `|` inside a piece is impossible (re.escape doesn't keep |
    # raw), so splitting is safe.
    raw_pieces = body.split("|")
    seeds: list[str] = []
    for piece in raw_pieces:
        # Reverse the multi-word substitution first.
        piece = piece.replace(r"[\s-]*", " ")
        # Then strip the re.escape backslashes. re.escape escapes
        # characters by prefixing `\`; the inverse is removing any
        # `\` that precedes a non-word character.
        unescaped = re.sub(r"\\(.)", r"\1", piece)
        seed = unescaped.strip()
        if seed:
            seeds.append(seed)
    return seeds


def _build_brief_text(candidate) -> str:
    """Build a context string from the candidate's brief columns
    (headline / facts / sections JSON) so the LLM expansion has
    the same context the form gives it at create-time.
    """
    parts: list[str] = []
    if getattr(candidate, "headline", None):
        parts.append(candidate.headline)
    facts = getattr(candidate, "facts_json", None) or []
    for f in facts:
        if isinstance(f, dict):
            label = f.get("label", "")
            val = f.get("value", "")
            if val:
                parts.append(f"{label}: {val}" if label else val)
    sections = getattr(candidate, "sections_json", None) or []
    for s in sections:
        if isinstance(s, dict) and s.get("body"):
            parts.append(s["body"])
    return " \n".join(parts).strip()


def _expand_profile_inplace(
    profile: dict[str, Any],
    brief_text: str,
) -> tuple[int, int]:
    """Re-expand the filter keywords inside a single candidate's
    `matcher_profile_json`. Mutates the dict and returns
    `(old_total_seeds, new_total_seeds)` for logging.

    Uses LLM expansion (Haiku) as the primary path with the brief
    text as context — works for ANY domain without a hardcoded
    synonym map. Falls back to the local synonym map on API
    failures.

    Touches only `shortlist_filter.name_keywords` and
    `shortlist_filter.geo_keywords` — scoring keywords stay
    untouched by design.
    """
    sf = profile.get("matcher", {}).get("shortlist_filter", {})
    if not sf:
        return 0, 0

    old_name_pattern = sf.get("name_keywords") or ""
    old_geo_pattern = sf.get("geo_keywords") or ""

    name_seeds = _regex_to_seeds(old_name_pattern)
    geo_seeds = _regex_to_seeds(old_geo_pattern)
    old_total = len(name_seeds) + len(geo_seeds)

    # LLM expansion with brief context — domain-agnostic. The
    # function falls back to local synonyms internally on errors,
    # so we always get a non-empty list.
    expanded_names = _expand_keywords_via_llm(name_seeds, "name", brief_text)
    expanded_geos = _expand_keywords_via_llm(geo_seeds, "geo", brief_text)
    new_total = len(expanded_names) + len(expanded_geos)

    sf["name_keywords"] = _kw_list_to_regex(expanded_names)
    sf["geo_keywords"] = _kw_list_to_regex(expanded_geos)
    return old_total, new_total


def main() -> int:
    SessionLocal = get_sessionmaker()
    updated = 0
    with SessionLocal() as db:
        candidates = db.query(Candidate).all()
        if not candidates:
            print("No candidates in DB — nothing to backfill.")
            return 0

        for cand in candidates:
            profile = cand.matcher_profile_json or {}
            if not profile:
                print(f"  {cand.id}: no matcher_profile_json (skipped)")
                continue

            brief_text = _build_brief_text(cand)
            old_n, new_n = _expand_profile_inplace(profile, brief_text)
            cand.matcher_profile_json = profile
            updated += 1
            print(
                f"  {cand.id}: {old_n} seed keyword(s) → "
                f"{new_n} after expansion"
            )

        db.commit()

    print(f"\nBackfill complete — {updated} candidate(s) updated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
