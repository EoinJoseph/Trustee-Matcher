"""
Canonical form of a candidate brief for cache-key hashing.

Why this exists: the eval caches (`advertised_eval_cache`, `eval_cache`)
key per-role results on a hash of the candidate brief. Without
normalisation, two briefs that are semantically identical but
serialise to slightly different JSON (whitespace, missing-vs-empty
fields, keyword-list reorder) produce different hashes — and every
cached score gets invalidated for nothing. Each invalidation is a
£0.30-£1.50 re-run.

Concrete failure modes this fixes:

  1. **Trailing whitespace.** "Surrey" vs "Surrey ". Researcher
     opens the edit form, the form's value attribute renders the
     stored "Surrey" + the form sometimes injects a trailing space
     on round-trip. Save → different hash → full re-score.

  2. **Empty string vs missing key.** Some endpoints serialise an
     unset optional field as `""`, others omit it. Equivalent in
     meaning, different in JSON.

  3. **Keyword list re-order.** `["theatre", "music"]` vs
     `["music", "theatre"]`. The form preserves whatever order the
     researcher typed; a UI tweak that sorts alphabetically would
     otherwise invalidate every cache once.

  4. **Internal-only metadata.** `updated_at`, db row IDs, or any
     field that changes on every save without changing meaning.
     None of these should ever participate in the cache key.

What we DON'T do (deliberately):

  - **Lowercase narrative text.** Section bodies like "Motivation"
    paragraphs use proper English capitalisation that Sonnet may
    pick up on (it certainly picks up on tone). We strip
    whitespace but leave casing alone.

  - **Sort lists of dicts.** Facts (`[{label, value}, ...]`) and
    sections (`[{heading, body}, ...]`) have an order the
    researcher chose for the candidate page display. The current
    form always writes them in the same canonical order anyway,
    so they don't churn in practice.

  - **Strip the compiled-regex matcher_profile.** After tonight's
    form-redesign refactor the regex patterns are auto-derived
    from the facts. If facts are stable, the regex output is
    stable. Hashing the regex pattern alongside the facts gives
    us belt-and-braces — if the regex compiler is ever rewritten,
    every cache invalidates once (acceptable; deliberate).

Shared between both pipelines so a candidate edited via the web app
has the same hash whether the advertised or unadvertised matcher
reads it.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

# Field names anywhere in the brief that should be stripped from the
# canonical form. These are metadata that doesn't affect Sonnet's
# response but DOES change on every save — exactly the thing we want
# the cache key to ignore.
#
# We match on key name regardless of nesting depth. Adding a new field
# to this set is the right answer when you discover another source of
# spurious invalidation.
_METADATA_KEYS = frozenset({
    "id",
    "candidate_id",
    "created_at",
    "updated_at",
    "archived_at",
    "last_scored_at",
    "source_refreshed_at",
})


def _canonicalize_value(v: Any) -> Any:
    """Recursive normaliser. Returns None for values that should be
    dropped entirely (empty strings, empty lists, empty dicts).
    """
    if v is None:
        return None
    if isinstance(v, str):
        stripped = v.strip()
        return stripped if stripped else None
    if isinstance(v, bool):
        # bool must precede int because `isinstance(True, int)` is True
        return v
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, dict):
        canonical: dict[str, Any] = {}
        for k in sorted(v.keys()):
            if k in _METADATA_KEYS:
                # Skip metadata that changes per-save without changing
                # what Sonnet would respond to.
                continue
            sub = _canonicalize_value(v[k])
            if sub is not None:
                canonical[k] = sub
        return canonical or None
    if isinstance(v, list):
        items = [_canonicalize_value(x) for x in v]
        items = [x for x in items if x is not None]
        # Sort lists of strings (keyword lists) so the cache key
        # doesn't churn on a UI tweak that reorders them. Lists of
        # dicts (facts, sections) we leave alone — researcher chose
        # the display order, and the form always writes them in the
        # same order anyway.
        if items and all(isinstance(x, str) for x in items):
            items = sorted(items)
        return items or None
    # Fallback for unknown types — let json.dumps default=str handle
    # them at hash time. The default behaviour is fine; we only get
    # here for datetimes / Decimals / etc which aren't expected in a
    # brief but might appear via some future field.
    return v


def canonical_brief(brief: dict) -> Any:
    """Return the canonical form of `brief`. See module docstring
    for the normalisation contract.

    Tolerant of `None` and non-dict inputs — callers pass whatever
    the DB / matcher dict produced, and unexpected shapes shouldn't
    crash the hash. A non-dict input just round-trips through the
    string/list/scalar branches above.
    """
    return _canonicalize_value(brief) or {}


def hash_brief(brief: dict) -> str:
    """Stable SHA-1 of the canonical brief.

    Replaces the older `json.dumps(brief, sort_keys=True)` approach,
    which was sensitive to whitespace and list-order churn that
    didn't actually change anything Sonnet would care about. The new
    hash invalidates the cache when (and only when) meaningful brief
    content changes.

    Same algorithm on both pipelines — a candidate's advertised and
    unadvertised caches now agree on what counts as "the same brief".
    """
    canonical = canonical_brief(brief)
    payload = json.dumps(canonical, sort_keys=True, default=str)
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()
