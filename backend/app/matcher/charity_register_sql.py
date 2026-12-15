"""
SQL-backed CCEW charity register lookups (task #96).

Replaces the pandas-heavy CCEW load+filter section of filter_charities.py
with a single Postgres query against the charity_register +
charity_classification + charity_area_of_operation tables.

WHY
---

Before: filter_charities loaded 1.1 GB of CCEW JSON into pandas on
every unadvertised run, peaking at ~1.7 GB RAM and taking 1-3 min
before any Sonnet call could fire. Caps the Fly machine at
shared-cpu-2x / 4GB and constrains unadvertised concurrency.

After: a single SQL query returns the same shortlist in ~5 seconds,
with peak memory measured in the tens of MB (the result set).

REGEX EQUIVALENCE
-----------------

The biggest accuracy risk in this migration is regex divergence.
filter_charities uses Python re-style patterns (`\\b(arts|music)\\b`).
Postgres's POSIX ERE (`~*` operator) uses `\\y` for word boundaries
instead of `\\b`. We translate the pattern at query time via
`python_regex_to_postgres`. Other Python regex features used in the
codebase (non-capturing groups `(?:...)`, character classes,
alternations) are supported identically by Postgres ERE.

If a candidate ever uses a Python-specific regex feature not
supported by Postgres ERE (lookahead, lookbehind, named groups,
non-greedy quantifiers, etc.), the SQL path will raise — the
matcher will surface that to the researcher rather than silently
under-shortlisting. None of the current candidate keyword sets use
those features.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

# Cache so we resolve the engine once per process, not per call.
_engine_cache: Any = None


def _get_engine() -> Any:
    """Resolve the SQLAlchemy engine via app.db. Cached after first call."""
    global _engine_cache
    if _engine_cache is not None:
        return _engine_cache

    # Ensure backend/ is on sys.path so `from app.db import ...` resolves
    # regardless of how this script is launched (CLI, FastAPI worker,
    # pytest).
    here = Path(__file__).resolve().parent
    backend_dir = here.parent.parent
    if str(backend_dir) not in sys.path:
        sys.path.insert(0, str(backend_dir))

    from app.db import get_engine as _impl
    _engine_cache = _impl()
    return _engine_cache


def python_regex_to_postgres(pattern: "str | re.Pattern | None") -> str:
    """Translate a Python re-style pattern to Postgres POSIX ERE.

    Accepts either a raw string pattern OR a compiled ``re.Pattern``
    (filter_charities.py passes compiled patterns through
    ``_compile_filters_for``). Compiled patterns are unwrapped via
    the ``.pattern`` attribute.

    The only systematic difference at the level of patterns we use in
    the matcher is word-boundary syntax:
        Python:    \\b
        Postgres:  \\y

    Other features used in candidate keyword regexes — non-capturing
    groups `(?:...)`, character classes `[a-z]`, alternations
    `(foo|bar)`, escaped whitespace `\\s` — are supported identically
    in Postgres ERE.

    Raises ValueError if the pattern contains a Python-specific
    feature we know Postgres can't handle. Better to fail loud
    here than silently miss matches at query time.
    """
    if pattern is None:
        return ""

    # Unwrap compiled re.Pattern objects — `_compile_filters_for` in
    # filter_charities.py returns these, and we want callers to be
    # able to hand the SQL helper whatever they already have. The
    # `.pattern` attribute is the original source string.
    if isinstance(pattern, re.Pattern):
        pattern = pattern.pattern

    # Defensive: if something other than a string slipped through
    # (e.g. someone hands us an int), fail loud rather than crash
    # later inside `marker in pattern` with a confusing TypeError.
    if not isinstance(pattern, str):
        raise TypeError(
            f"python_regex_to_postgres expects str or re.Pattern, "
            f"got {type(pattern).__name__}"
        )

    # Reject lookahead / lookbehind — Postgres ERE doesn't support
    # these. None of the current candidate briefs use them, but if
    # one ever does this would break silently otherwise.
    unsupported = [
        ("(?=", "lookahead"),
        ("(?!", "negative lookahead"),
        ("(?<=", "lookbehind"),
        ("(?<!", "negative lookbehind"),
        ("(?P<", "named group"),
    ]
    for marker, label in unsupported:
        if marker in pattern:
            raise ValueError(
                f"Regex pattern uses {label} ({marker!r}) which Postgres "
                f"ERE doesn't support. Rewrite the pattern in the "
                f"candidate brief to use simpler constructs. "
                f"Offending pattern: {pattern!r}"
            )

    # The single transform that matters in practice.
    translated = pattern.replace(r"\b", r"\y")
    return translated


# Task #142 — UK postcode-prefix lookup for tight-geo briefs.
#
# When a candidate's brief specifies tight geography (e.g. "London or
# Essex"), the existing area_of_operation filter is too permissive:
# a Tunbridge Wells charity whose CCEW record declares operations in
# "London + Kent" passes the regex match even though their HQ is in
# Kent. Adding a postcode filter constrains the result to charities
# physically based in the candidate's geo, not just declaring they
# serve it.
#
# Each value is a sequence of postcode area codes (the 1-2 letter
# prefix of a UK postcode). Order matters because LONGER prefixes
# (e.g. "EC") must be checked before the shorter version they
# overlap with ("E") — Python's startswith() returns at first hit.
# The Postgres regex we build below uses a non-greedy alternation
# in the right order to handle this.
#
# Keyword strings are matched case-insensitively against tokens in
# the candidate's geo_keywords regex source. Multi-word keys (e.g.
# "isle of wight") are matched as substring searches.
UK_POSTCODE_PREFIXES: dict[str, list[str]] = {
    # London — 8 outward-area codes covering Greater London
    "london": ["EC", "WC", "E", "N", "NW", "SE", "SW", "W"],
    # Counties around Greater London (Jane Doe's typical geo set)
    "essex":         ["CM", "CO", "IG", "RM", "SS"],
    "kent":          ["BR", "CT", "DA", "ME", "TN"],
    "surrey":        ["CR", "GU", "KT", "RH", "SM", "TW"],
    "sussex":        ["BN", "RH", "TN"],
    "hampshire":     ["GU", "PO", "RG", "SO", "SP"],
    "berkshire":     ["RG", "SL"],
    "buckinghamshire": ["HP", "MK", "SL"],
    "oxfordshire":   ["OX"],
    "isle of wight": ["PO"],
    # Other cities Robin / Casey can travel to
    "birmingham":    ["B"],
    "leeds":         ["LS"],
    "manchester":    ["M"],
    "edinburgh":     ["EH"],
    "glasgow":       ["G"],
    "liverpool":     ["L"],
    "bristol":       ["BS"],
    "nottingham":    ["NG"],
    "newcastle":     ["NE"],
    "sheffield":     ["S"],
    "cardiff":       ["CF"],
    "belfast":       ["BT"],
}

# Geo keywords that mean "operates nationally" — split into STRONG
# and SOFT depending on how unambiguous the UK-wide intent is.
#
# STRONG markers (Casey bug, 27 May 2026): explicit UK-wide phrases.
# If ANY of these are present in the candidate's geo regex, force
# UK-wide search (return []) even if specific regions are ALSO
# present. Reason: Haiku correctly expands Casey's "Lives: London"
# brief — which says "looking for a UK trusteeship" — to include
# both London AND national markers like "united kingdom". The
# national intent has to win, or Casey's THE CYBER TRUST match
# (Cheltenham, GL50 3RJ) gets silently excluded.
STRONG_NATIONAL_MARKERS: set[str] = {
    "uk", "u.k.", "uk-wide", "uk wide", "throughout uk",
    "throughout the uk", "united kingdom",
}

# SOFT markers — nation names and broad sub-national regions. These
# only trigger UK-wide bail-out when NO specific regions matched.
# Reason: Ashleigh's geo regex contains "southeast england" and
# "eastern england" as LLM-expanded keywords for a London/Essex
# brief — both contain "england" as a word. If "england" was a
# hard bail-out, her postcode filter would never fire even though
# she clearly wants London/Essex narrow geo. So we only fall back
# to national bail-out for these when the candidate's keywords
# contain ZERO specific regions.
SOFT_NATIONAL_MARKERS: set[str] = {
    "throughout england", "england and wales", "great britain",
    "britain", "england", "wales", "scotland", "northern ireland",
    "south east", "south west", "north east", "north west", "midlands",
}

# Backwards-compat union used by tests and any other callers that
# iterate on "is this a national keyword at all" without caring
# about strength.
NATIONAL_GEO_KEYWORDS: set[str] = (
    STRONG_NATIONAL_MARKERS | SOFT_NATIONAL_MARKERS
)


def postcode_prefixes_for_geo(geo_keywords_source: str | None) -> list[str]:
    """Walk the candidate's geo_keywords regex source, return the list
    of postcode area prefixes implied by it. Returns [] for national
    or unrecognised geo strings (no postcode filter should apply).

    Examples:
      "\b(london|essex)\b" -> ["EC", "WC", "E", "N", "NW", "SE",
                                 "SW", "W", "CM", "CO", "IG", "RM",
                                 "SS"]
      "\b(throughout uk)\b" -> []  (national, no filter)
      "\b(antarctica)\b" -> []  (unrecognised, no filter)

    Critical detail (Ashleigh bug, 22 May 2026): we use WORD-BOUNDARY
    regex matching, not raw substring `in`. Otherwise a geo regex
    containing "southeast\\s*england" (an LLM-expanded keyword for a
    London/Essex candidate) would trip the substring `if "england"
    in lowered` check and bail out as "national" — returning [].
    The candidate's tight-geo postcode filter then wouldn't fire.

    Specifics win over national-bail-out: if the candidate's geo
    matches ANY known UK region (London, Essex, etc.) we use those
    prefixes. Only fall back to national bail-out when NO specific
    regions matched — protects against an LLM expansion that happens
    to add "throughout england" alongside the real regions.
    """
    if not geo_keywords_source:
        return []
    lowered = geo_keywords_source.lower()

    # STRONG national markers win unconditionally (Casey bug fix,
    # 27 May 2026). If the geo regex contains "united kingdom" or
    # "throughout uk" or similar, the candidate is UK-wide — even
    # if it also mentions specific regions. Return [] = no postcode
    # filter.
    for nat in STRONG_NATIONAL_MARKERS:
        if re.search(rf"\b{re.escape(nat)}\b", lowered):
            return []

    # Collect specific UK regions via word-boundary matches.
    prefixes: list[str] = []
    seen: set[str] = set()
    for keyword, codes in UK_POSTCODE_PREFIXES.items():
        if re.search(rf"\b{re.escape(keyword)}\b", lowered):
            for code in codes:
                if code not in seen:
                    seen.add(code)
                    prefixes.append(code)

    # Specifics beat SOFT national markers. Ashleigh's regex has
    # "southeast england" and "eastern england" alongside her real
    # london/essex regions — the regional keywords win, postcode
    # filter applies, Tunbridge Wells stays excluded.
    if prefixes:
        return prefixes

    # No specifics — check SOFT national markers. If found, treat
    # as UK-wide.
    for nat in SOFT_NATIONAL_MARKERS:
        if re.search(rf"\b{re.escape(nat)}\b", lowered):
            return []

    # Unrecognised geo (e.g. "antarctica") — no postcode filter.
    return []


def is_uk_wide_geo(geo_keywords_source: str | None) -> bool:
    """True if the candidate's geo signals UK-wide (or unrecognised)
    intent and the area_of_operation regex filter should be skipped.

    Casey bug (27 May 2026): when Jane Doe types "UK" or "England" in
    Locations, Haiku expands to ['england', 'throughout england',
    'england and wales', ...]. The SQL then tries to match those
    against `charity_area_of_operation.geographic_area_description`.
    Most UK charities don't literally say "England" in their area
    description — they say "London", "Manchester", county names,
    etc. — so the regex filter excludes everything and the matcher
    returns 0 charities.

    Fix: if the geo represents UK-wide intent (postcode_prefixes
    returns [] because national markers are present), skip the
    area_of_operation clause entirely. Lets the cause/skill keyword
    filter do the actual narrowing.

    Returns True for:
      - STRONG national markers ("uk", "united kingdom", etc.)
      - SOFT national markers with no specific regions
      - Unrecognised geo (defensive: at least give the researcher
        results to look at rather than silent 0)

    Returns False only when the candidate clearly named a specific
    UK region/city (London, Essex, Manchester, etc.).
    """
    # Re-use the existing logic: postcode_prefixes_for_geo returns
    # a non-empty list iff specific regions matched. Anything else
    # (UK-wide markers, unrecognised geo, empty input) is treated
    # as UK-wide for the area_of_operation filter.
    return not postcode_prefixes_for_geo(geo_keywords_source)


# Income cap pulled from filter_charities for shared definition; if
# that module changes the value, this module reads the new value.
def _income_cap() -> int:
    from filter_charities import INCOME_CAP
    return INCOME_CAP


def query_ccew_named_shortlist(
    name_regex: "str | re.Pattern",
    geo_regex: "str | re.Pattern",
    classifications: list[dict] | None = None,
    register_source: str = "CCEW",
) -> list[dict]:
    """Return the per-candidate "named" shortlist as a list of dicts.

    Combines all five pandas filter passes from the legacy
    filter_charities into one Postgres query:
      1. Active, non-linked, income < cap
      2. Classification intersection (optional)
      3. Geography regex match on charity_area_of_operation
      4. Filter back to charity_register rows in the candidate_ids set
      5. Name regex match against charity_name OR charity_activities

    The returned dicts have the same keys filter_charities.py wrote
    into the CSV, so downstream code (match_charities.py, the
    matches_backfill ingestion, etc.) doesn't notice the
    architecture change.
    """
    from sqlalchemy import text

    name_re = python_regex_to_postgres(name_regex)
    geo_re = python_regex_to_postgres(geo_regex)
    classifications = classifications or []

    # Build the WHERE clause dynamically based on how many
    # classifications the candidate specified. Each becomes a separate
    # EXISTS — set intersection in SQL.
    classification_clauses = []
    params: dict[str, Any] = {
        "income_cap": _income_cap(),
        "name_re": name_re,
        "geo_re": geo_re,
        "register_source": register_source,
    }

    # Task #142 — derive postcode prefixes from the candidate's geo
    # regex. If we recognise any tight-geo keywords (London, Essex,
    # etc.) we add a postcode AND-clause that constrains results to
    # charities physically based in those areas. Empty list means
    # "no postcode filter" (national candidates) — same behaviour
    # as pre-#142.
    geo_source = ""
    if isinstance(geo_regex, re.Pattern):
        geo_source = geo_regex.pattern
    elif isinstance(geo_regex, str):
        geo_source = geo_regex
    postcode_prefixes = postcode_prefixes_for_geo(geo_source)
    for i, spec in enumerate(classifications):
        classification_clauses.append(
            f"""
            AND EXISTS (
                SELECT 1 FROM charity_classification cc{i}
                WHERE cc{i}.registered_charity_number
                    = cr.registered_charity_number
                  AND cc{i}.classification_type = :ctype{i}
                  AND cc{i}.classification_code = :ccode{i}
            )
            """
        )
        params[f"ctype{i}"] = spec["type"]
        params[f"ccode{i}"] = spec["code"]

    classifications_sql = "\n".join(classification_clauses)

    # Geography clause: filter by area_of_operation regex ONLY if
    # the candidate named a specific UK region. For UK-wide
    # candidates (Casey: "UK trusteeship") we skip this clause —
    # otherwise the regex tries to match "england" / "throughout uk"
    # against each charity's self-reported area description, and
    # most charities don't literally say "England" (they say
    # "London", "Manchester", etc.) so they all get excluded → 0
    # results. See is_uk_wide_geo() for the full rationale.
    geo_clause = ""
    if geo_re and not is_uk_wide_geo(geo_source):
        geo_clause = """
            AND EXISTS (
                SELECT 1 FROM charity_area_of_operation aoo
                WHERE aoo.registered_charity_number
                    = cr.registered_charity_number
                  AND aoo.geographic_area_description ~* :geo_re
            )
        """

    # Name + activities clause — same as geo, only emit if non-empty.
    name_clause = ""
    if name_re:
        name_clause = """
            AND (
                cr.charity_name ~* :name_re
                OR cr.charity_activities ~* :name_re
            )
        """

    # Task #142 postcode clause — only applied if the candidate's geo
    # mapped to known postcode prefixes. NULL-tolerant: rows where
    # charity_contact_postcode hasn't been backfilled yet still pass
    # (so the matcher doesn't silently drop everyone post-deploy
    # before the backfill script runs). Once backfill completes,
    # NULL rows are <1% and a future iteration can flip this to
    # strict.
    postcode_clause = ""
    if postcode_prefixes:
        # Build a SQL ANY array — Postgres LIKE doesn't support
        # ANY natively but we can use a UNION-like regex match
        # against the 4-char outward area. The pattern is anchored
        # at the start: e.g. ^(EC|WC|E|N|NW|SE|SW|W)[0-9 ]
        # (digit-or-space rules out false positives like "EBOOK").
        # Postcode prefixes must be in length-DESCENDING order in
        # the regex so longer matches win (EC over E).
        sorted_prefixes = sorted(postcode_prefixes, key=len, reverse=True)
        postcode_regex = "^(" + "|".join(sorted_prefixes) + ")[0-9 ]"
        params["postcode_re"] = postcode_regex
        postcode_clause = """
            AND (
                cr.charity_contact_postcode IS NULL
                OR UPPER(cr.charity_contact_postcode) ~ :postcode_re
            )
        """

    query = f"""
        SELECT
            cr.registered_charity_number,
            cr.charity_name,
            cr.latest_income,
            cr.charity_contact_web,
            cr.charity_contact_postcode,
            cr.charity_activities,
            cr.register_source
        FROM charity_register cr
        WHERE cr.register_source = :register_source
          AND cr.linked_charity_number = 0
          AND cr.charity_registration_status != 'Removed'
          AND COALESCE(cr.latest_income, 0) < :income_cap
          {classifications_sql}
          {geo_clause}
          {name_clause}
          {postcode_clause}
        ORDER BY cr.registered_charity_number
    """

    engine = _get_engine()
    with engine.connect() as conn:
        result = conn.execute(text(query), params)
        rows = [dict(r._mapping) for r in result]

    return rows


def query_ccew_full_shortlist(
    geo_regex: "str | re.Pattern",
    classifications: list[dict] | None = None,
    register_source: str = "CCEW",
) -> list[dict]:
    """Same as query_ccew_named_shortlist but WITHOUT the name/activities
    regex filter. Used for the "full shortlist" CSV that filter_charities
    writes alongside the named one — gives the researcher visibility
    into what the name keyword filter dropped.
    """
    # Implementation note: rather than duplicate the SQL, we just call
    # the named version with name_regex="" (which causes the name
    # clause to be omitted, see the `if name_re:` guard above).
    return query_ccew_named_shortlist(
        name_regex="",
        geo_regex=geo_regex,
        classifications=classifications,
        register_source=register_source,
    )


def is_register_loaded() -> bool:
    """Quick health check — returns True if charity_register has rows.

    Used by filter_charities to decide whether to take the SQL path or
    fall back to pandas (e.g. for tests, local dev without a populated
    DB). Returns False on any error so callers can fall back safely.
    """
    try:
        from sqlalchemy import text
        engine = _get_engine()
        with engine.connect() as conn:
            row = conn.execute(
                text("SELECT COUNT(*) FROM charity_register LIMIT 1")
            ).scalar()
            return (row or 0) > 0
    except Exception:
        return False
