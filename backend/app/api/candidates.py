"""
Candidates API routes.

Lists Step on Board candidates, serves per-candidate briefs, lets
researchers create new candidates, edit them, archive / unarchive
them, and delete archived rows entirely (admin only). Triggers
matcher runs.

In M1.0 the brief was hardcoded in the frontend TSX block. M1.1
moved it to the database (phase 1), made the backend matchers
candidate-aware (phase 3), shipped the create form (phase 4), and
moved match rows themselves into the DB (phase 5). M1.1.5 — this
chunk — adds edit / archive / delete so researchers can manage
their candidates over time without engineer intervention.

Endpoints:

    GET    /api/candidates                                     → list (active only)
    GET    /api/candidates?status=archived                     → archived only
    GET    /api/candidates?include_archived=true               → both
    GET    /api/candidates/{id}                                → detail
    POST   /api/candidates                                     → create
    PUT    /api/candidates/{id}                                → edit
    POST   /api/candidates/{id}/archive                        → soft-delete
    POST   /api/candidates/{id}/unarchive                      → restore
    DELETE /api/candidates/{id}                                → hard-delete (admin only)
    POST   /api/candidates/{id}/match-runs/{type}              → run matcher

All routes require an authenticated researcher; DELETE additionally
requires the caller's email to be on the `ADMIN_EMAILS` allow-list.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core import activity
from app.core.deps import current_admin, current_user
from app.core.ownership import (
    filter_candidates,
    is_admin,
    norm,
    visible_candidate,
    visible_organisation,
)
from app.db import get_db
from app.db.candidate_delete import delete_candidate_cascade, remove_files
from app.db.models import Candidate, Match, MatchRun
from app.matcher.prompt_rules import fast_model

router = APIRouter(prefix="/api/candidates", tags=["candidates"])

# Project root (four parents up from this file: api → app → backend → root).
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent.parent

# Global mutex for the trigger endpoint's check-and-spawn block. The
# in-flight guard reads the status file then spawns a subprocess —
# two concurrent requests for the same candidate can both pass the
# guard (TOCTOU race) and both spawn wrappers, leaving the user with
# 2 parallel matchers, 2x the API spend, and a cancel button that
# can only kill one of them. Serializing trigger calls eliminates
# the race. Single global lock (not per-candidate) is fine: trigger
# requests are infrequent (researcher clicks), the critical section
# is ~5ms (status read + status write + Popen), and the simplicity
# avoids the per-candidate-lock-dict eviction problem.
_TRIGGER_LOCK = threading.Lock()


# -----------------------------------------------------------
# GET endpoints (existing)
# -----------------------------------------------------------

@router.get("")
def list_candidates(
    user: str = Depends(current_user),  # noqa: ARG001 — required for auth gate
    db: Session = Depends(get_db),
    status_: Optional[str] = Query(
        None,
        alias="status",
        description=(
            "Filter by archive state: 'active' (default), 'archived' "
            "(only archived rows), or omit + set include_archived=true "
            "to get both."
        ),
    ),
    include_archived: bool = Query(
        False,
        description=(
            "When true, returns active AND archived candidates in one "
            "list. Ignored if `status` is set explicitly."
        ),
    ),
) -> dict:
    """List candidates the researcher can pick from.

    Default is the active list (matches M1.0/M1.1 behaviour — the
    page that shows up when you click "Candidates"). The `status`
    and `include_archived` query params are how the frontend's
    Archive view fetches the archived rows.
    """
    query = filter_candidates(db.query(Candidate), user)

    # Three branches:
    #   - status=archived          → archived-only
    #   - status=active            → active-only (same as default)
    #   - include_archived=true    → both (status overrides this)
    #   - default                  → active-only
    if status_ == "archived":
        query = query.filter(Candidate.archived_at.is_not(None))
    elif status_ == "active":
        query = query.filter(Candidate.archived_at.is_(None))
    elif status_ is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Unknown status filter {status_!r}. "
                f"Use 'active' or 'archived', or omit and set "
                f"include_archived=true."
            ),
        )
    elif not include_archived:
        query = query.filter(Candidate.archived_at.is_(None))

    rows = query.order_by(Candidate.name).all()
    # New close matches since each candidate was last opened (27 Nov 2026).
    from app.core.new_matches import for_candidates as _new_close

    fresh = _new_close(db, rows)
    return {
        "candidates": [
            {
                "id": c.id,
                "name": c.name,
                "headline": c.headline,
                "archived_at": (
                    c.archived_at.isoformat() if c.archived_at else None
                ),
                # Added 3 Nov 2026 for the dashboard's recent list.
                "organisation_id": c.organisation_id,
                "owner_email": c.owner_email,
                "updated_at": c.updated_at.isoformat() if c.updated_at else None,
                # Activity (27 Nov 2026): paused / archives-in-N-days labels.
                **activity.summary(c),
                "new_close_matches": fresh.get(c.id, []),
            }
            for c in rows
        ],
    }


@router.get("/{candidate_id}")
def get_candidate(
    candidate_id: str,
    track: bool = Query(False, description="the candidate page itself: counts as opening it"),
    user: str = Depends(current_user),  # noqa: ARG001 — required for auth gate
    db: Session = Depends(get_db),
) -> dict:
    """Return the full brief for one candidate.

    Archived candidates are still served by this endpoint — researchers
    need to see their data before deciding whether to unarchive or
    delete. The frontend uses the `archived_at` timestamp to render
    an "Archived" banner / different action buttons.
    """
    candidate = visible_candidate(db, candidate_id, user)
    if candidate is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown candidate {candidate_id!r}.",
        )
    # Activity (27 Nov 2026). `was_paused`: the daily refresh had been
    # skipping this candidate, so the page catches up on new roles.
    # Opening an archived candidate doesn't count; restoring does.
    info = activity.summary(candidate)
    was_paused = False
    if track and candidate.archived_at is None and activity.counts_as_activity(candidate, user):
        was_paused = info["paused"]
        activity.mark_active(db, candidate)
        info = activity.summary(candidate)
        if was_paused:
            # Catch up on the recruiter-website roles the daily refresh
            # skipped while nobody was opening this candidate.
            try:
                trigger_match_run(candidate_id, "advertised", BackgroundTasks(), user, db)
            except HTTPException:
                pass  # a run is already going
            except Exception:  # noqa: BLE001 — opening the page must never fail
                logging.getLogger(__name__).exception("Catch-up run failed for %s", candidate_id)
    return {
        **info,
        "was_paused": was_paused,
        "id": candidate.id,
        "owner_email": candidate.owner_email,
        "name": candidate.name,
        "headline": candidate.headline,
        "facts": candidate.facts_json,
        "sections": candidate.sections_json,
        "matcher_profile": candidate.matcher_profile_json,
        "archived_at": (
            candidate.archived_at.isoformat()
            if candidate.archived_at
            else None
        ),
    }


# -----------------------------------------------------------
# Helpers for converting researcher keyword lists → regex strings
# -----------------------------------------------------------

# -----------------------------------------------------------
# Keyword expansion — synonym maps for the unadvertised filter
# -----------------------------------------------------------
#
# Why this exists:
# The brief-edit form lets a researcher type a handful of obvious
# keywords ("performing arts, theatre, music") rather than the
# ~25 hyper-specific terms the matcher needs to actually pull a
# wide CCEW/OSCR/CCNI shortlist. Without expansion, a "performing
# arts" seed would match only charities with that literal phrase
# in their name — missing Royal Opera, Manchester Camerata,
# Sheffield Theatres, the Birmingham Royal Ballet, etc.
#
# The maps below pair common seed terms with their well-known
# expansions. When a researcher types a seed, the server adds the
# synonyms to the keyword list BEFORE compiling the regex.
# Researchers who already type wide lists aren't affected — their
# extras dedup harmlessly into the same regex.
#
# Two maps: one for charity NAME keywords (theatre/music/etc), one
# for geographic-area keywords (counties/cities under regional
# headings). Lookup is case-insensitive, dedup is case-insensitive,
# original casing is preserved on first occurrence.
#
# Adding entries: keep the canonical seed lowercase and add the
# wider list in lowercase. Order within a value list doesn't
# matter — the regex is union-shaped (`|`).

_NAME_SYNONYMS: dict[str, list[str]] = {
    # Performing arts cluster — Robin's seeds expand here.
    "arts": [
        "theatre", "theater", "music", "musical", "drama",
        "dance", "dancing", "performing arts", "performing art",
        "orchestra", "orchestral", "choir", "choral", "chorus",
        "ballet", "opera", "operatic", "shakespeare",
        "jazz", "symphony", "festival", "ensemble",
        "philharmonic", "chamber", "conservatoire",
        "concert", "recital", "vocal", "vocals", "voice",
        "singers", "singing", "string", "brass",
    ],
    "performing arts": [
        "theatre", "theater", "music", "drama", "dance",
        "orchestra", "ballet", "opera", "performing art",
        "ensemble", "philharmonic", "chamber",
    ],
    "theatre": ["theater", "drama", "shakespeare", "playhouse", "stage"],
    "music": [
        "musical", "orchestra", "orchestral", "choir", "choral",
        "ballet", "opera", "jazz", "symphony", "chamber", "vocal",
        "concert", "recital", "ensemble", "philharmonic", "brass",
        "string", "singers", "singing",
    ],
    # Sport / recreation.
    "sport": [
        "sports", "athletics", "fitness", "exercise", "leisure",
        "recreation", "physical activity", "active",
    ],
    "sports": ["sport", "athletics", "fitness", "leisure", "recreation"],
    # Health / wellbeing / care.
    "health": [
        "medical", "healthcare", "hospital", "hospice", "clinic",
        "wellbeing", "patient", "nhs",
    ],
    "mental health": [
        "wellbeing", "mind", "depression", "anxiety", "counselling",
        "therapy", "psychological",
    ],
    # Education / schools / learning.
    "education": [
        "school", "schools", "academy", "academies", "university",
        "college", "learning", "teaching", "student", "literacy",
        "tutoring", "pupil",
    ],
    "young people": [
        "youth", "young", "children", "child", "teenager",
        "adolescent", "kid", "kids", "junior",
    ],
    "youth": [
        "young", "children", "child", "teenager", "young people",
        "kids", "adolescent",
    ],
    "children": [
        "child", "young", "youth", "young people", "kids",
        "adolescent", "infant", "junior",
    ],
    # Environment / climate / nature.
    "environment": [
        "environmental", "climate", "conservation", "wildlife",
        "nature", "sustainability", "ecology", "green",
        "biodiversity",
    ],
    # Elderly / older / age.
    "elderly": ["older", "age", "ageing", "aging", "senior", "pensioner"],
    "older people": ["elderly", "age", "ageing", "senior", "pensioner"],
    # Disability / accessibility / neurodiverse.
    "disability": [
        "disabled", "accessibility", "accessible", "inclusive",
        "special needs", "neurodiverse", "autism", "learning disability",
    ],
    # Homelessness / housing / shelter.
    "homelessness": [
        "homeless", "housing", "shelter", "accommodation",
        "rough sleeper", "rough sleeping",
    ],
    "housing": ["homeless", "shelter", "accommodation", "tenant", "rent"],
    # Digital / cyber / online safety cluster — Casey lives here.
    # The map intentionally cross-references each seed to the others
    # so a researcher who types ANY of "cyber", "online safety",
    # "digital harm" gets the full cluster expansion.
    "digital": [
        "cyber", "cybersecurity", "online", "online safety",
        "technology", "tech", "internet", "data",
        "digital inclusion", "digital harm", "digital safety",
        "e-safety", "fraud",
    ],
    "cyber": [
        "digital", "cybersecurity", "cyber security", "cyber-security",
        "online", "online safety", "technology", "internet",
        "fraud", "scam", "digital harm", "e-safety",
    ],
    "cyber security": [
        "cyber", "cybersecurity", "digital", "online safety",
        "internet safety", "technology", "fraud", "online", "e-safety",
    ],
    "cyber-security": [
        "cyber", "cybersecurity", "digital", "online safety",
        "internet safety", "technology", "fraud", "online", "e-safety",
    ],
    "cybersecurity": [
        "cyber", "cyber security", "digital", "online safety",
        "internet safety", "technology", "fraud", "e-safety",
    ],
    "online safety": [
        "cyber", "digital", "internet safety", "online harm",
        "e-safety", "child safety online", "digital safety",
        "digital harm", "safeguarding",
    ],
    "online harm": [
        "online safety", "digital harm", "cyber abuse", "cyber",
        "internet safety", "e-safety", "safeguarding",
    ],
    "digital harm": [
        "online harm", "online safety", "internet safety", "cyber",
        "cyber abuse", "e-safety", "digital safety", "safeguarding",
    ],
    "internet safety": [
        "online safety", "cyber", "digital safety", "e-safety",
        "online harm", "child safety online",
    ],
    "e-safety": [
        "online safety", "internet safety", "digital safety",
        "cyber", "online harm",
    ],
    "safeguarding": [
        "safety", "protection", "child protection", "online safety",
        "safe", "abuse prevention",
    ],
    "fraud": [
        "scam", "financial crime", "online fraud", "cyber",
        "cybercrime", "consumer protection",
    ],
    # Legal / advocacy / rights.
    "legal": ["law", "advocacy", "justice", "rights", "court", "tribunal"],
    "advocacy": ["legal", "rights", "campaign", "lobby"],
    # Finance / treasurer / accounting.
    "finance": [
        "financial", "treasurer", "accounting", "accountant",
        "audit", "bookkeeping",
    ],
    # Faith / religion.
    "faith": ["church", "religious", "religion", "christian", "interfaith"],
    # Community / outreach (very broad — keep conservative).
    "community": ["neighbourhood", "local", "outreach"],
}

_GEO_SYNONYMS: dict[str, list[str]] = {
    # UK regions and the counties / cities they contain.
    "south east": [
        "surrey", "kent", "sussex", "east sussex", "west sussex",
        "hampshire", "berkshire", "buckinghamshire", "oxfordshire",
        "isle of wight",
    ],
    "south west": [
        "devon", "cornwall", "dorset", "somerset", "wiltshire",
        "gloucestershire", "bristol", "bath",
    ],
    "north west": [
        "manchester", "liverpool", "cheshire", "lancashire",
        "cumbria", "merseyside",
    ],
    "north east": [
        "newcastle", "sunderland", "northumberland", "durham",
        "teesside", "middlesbrough", "tyne and wear",
    ],
    "yorkshire": [
        "leeds", "sheffield", "bradford", "york", "hull",
        "north yorkshire", "south yorkshire", "west yorkshire",
        "east riding",
    ],
    "midlands": [
        "west midlands", "east midlands", "birmingham", "nottingham",
        "leicester", "derby", "coventry", "warwickshire",
        "staffordshire", "worcestershire", "shropshire",
        "northamptonshire", "lincolnshire",
    ],
    "east of england": [
        "norfolk", "suffolk", "essex", "cambridgeshire",
        "bedfordshire", "hertfordshire",
    ],
    "scotland": [
        "edinburgh", "glasgow", "aberdeen", "dundee", "scottish",
        "lothian", "highlands",
    ],
    "wales": ["cardiff", "swansea", "welsh", "newport"],
    "northern ireland": ["belfast", "ulster", "derry", "antrim"],
    "uk-wide": [
        "throughout england", "england and wales", "united kingdom",
        "throughout uk", "nationwide",
    ],
    "uk wide": [
        "throughout england", "england and wales", "united kingdom",
        "throughout uk", "nationwide",
    ],
    "london": [
        "greater london", "central london", "north london",
        "south london", "east london", "west london",
    ],
}


def _expand_keywords(seeds: list[str], synonyms: dict[str, list[str]]) -> list[str]:
    """Expand a list of seed keywords via a synonym map. Returns a
    deduplicated list (case-insensitive) preserving the order of
    first appearance. Seeds not in the map pass through unchanged.

    Researchers can type a few obvious terms ("arts", "young people")
    and the server fills in the well-known wider vocabulary so the
    unadvertised filter actually pulls a meaningful shortlist.
    """
    out: list[str] = []
    seen: set[str] = set()
    for raw in seeds:
        kw = raw.strip()
        if not kw:
            continue
        key = kw.lower()
        if key not in seen:
            seen.add(key)
            out.append(kw)
        for syn in synonyms.get(key, []):
            syn_key = syn.lower()
            if syn_key not in seen:
                seen.add(syn_key)
                out.append(syn)
    return out


def _brief_text_for_llm(payload) -> str:
    """Flatten a brief payload into a short prose blob for the LLM.

    Includes the headline, all fact values, and section bodies — the
    same text a researcher would read to understand the candidate.
    Keeps the LLM grounded in WHAT this candidate is actually about,
    so its keyword expansion targets the right domain rather than
    generic charity vocab.
    """
    parts: list[str] = []
    head = getattr(payload, "headline", None)
    if head:
        parts.append(head)
    for f in getattr(payload, "facts", []) or []:
        val = getattr(f, "value", None) or (f.get("value") if isinstance(f, dict) else None)
        label = getattr(f, "label", None) or (f.get("label") if isinstance(f, dict) else None)
        if val:
            parts.append(f"{label}: {val}" if label else str(val))
    for s in getattr(payload, "sections", []) or []:
        body = getattr(s, "body", None) or (s.get("body") if isinstance(s, dict) else None)
        if body:
            parts.append(str(body))
    return " \n".join(parts).strip()


def _tokenize_seeds(seeds: list[str]) -> list[str]:
    """Smart-tokenize researcher-entered seeds.

    Casey bug (27 May 2026): Jane Doe typed prose like "Online safety /
    digital harm / cyber-security focused charity — wants the
    technical side of the mission to matter, not be a side note"
    into Causes/interests. Form-side comma-splitter turned it into
    one massive "keyword" plus a sentence fragment. Haiku then
    silently failed (probably the long-prose seed confused it), and
    the fallback used the raw seeds verbatim — producing a regex
    that matched nothing in the entire UK charity register.

    This function defensively re-tokenizes each seed by additional
    common researcher-typing delimiters (`/`, `;`, em/en dashes,
    pipes) and DROPS sentence fragments over 5 words. Result: even
    if Jane Doe types prose, we get usable search terms downstream.

    Examples:
      ["Online safety / digital harm / cyber-security focused charity"]
        -> ["Online safety", "digital harm", "cyber-security focused charity"]
      ["asthma and heart disease"]
        -> ["asthma and heart disease"]  (4 words, kept)
      ["wants the technical side of the mission to matter"]
        -> []  (9 words, dropped as prose)
    """
    out: list[str] = []
    seen: set[str] = set()
    for s in seeds:
        if not s or not s.strip():
            continue
        # Split by delimiters researchers reach for when listing
        # multiple things without thinking "comma-separated".
        parts = re.split(r"[/;—–|]", s)
        for part in parts:
            part = part.strip()
            if not part:
                continue
            # Drop sentence fragments: anything over 5 words is
            # almost certainly prose ("wants the technical side of
            # the mission to matter") rather than a keyword. Real
            # keywords are 1-5 words ("cyber security", "online
            # safety education", "asthma and heart disease").
            if len(part.split()) > 5:
                continue
            key = part.lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(part)
    return out


def _expand_keywords_via_llm(
    seeds: list[str],
    kind: str,
    brief_text: str,
) -> list[str]:
    """Use Claude Haiku to expand seed keywords into a comprehensive
    domain-aware list. Works for ANY candidate domain without needing
    a hardcoded synonym map per topic.

    Args:
        seeds: The keyword seeds the researcher typed in the form.
        kind: "name" (charity-name keywords) or "geo" (geographic-
            area-of-operation keywords). Tunes the prompt slightly.
        brief_text: The candidate's brief prose; gives the LLM
            context so it can target the right vocabulary.

    Returns:
        A deduplicated keyword list. Falls back to the local
        synonym-map expansion on ANY error (no API key, network
        blip, malformed response) — researchers always get
        SOMETHING, never an empty filter.
    """
    # Defensively tokenize prose into searchable phrases. See
    # _tokenize_seeds for the Casey bug rationale.
    seeds_clean = _tokenize_seeds(seeds)
    if not seeds_clean:
        return []
    try:
        from anthropic import Anthropic  # type: ignore[import-not-found]
        client = Anthropic()

        if kind == "name":
            instr = (
                "Return a JSON array of 25-45 lowercase keywords or "
                "short phrases that commonly appear in the NAMES of "
                "UK registered charities focused on this candidate's "
                "area. Include synonyms, near-synonyms, related "
                "sub-topics, common abbreviations, and beneficiary "
                "groups the candidate would care about. Plain English "
                "only — no regex, no punctuation. Keep each entry "
                "short (1-3 words)."
            )
        else:
            # Geo expansion is DELIBERATELY conservative (Ashleigh bug,
            # 22 May 2026). The previous prompt asked for "12-25
            # regions the candidate could realistically serve from or
            # travel to" — which expanded "london or essex" to include
            # kent, surrey, hertfordshire, suffolk, cambridgeshire, etc.
            # That breadth defeats the postcode-geo filter (#142): if
            # kent is in the keyword set, kent postcodes pass the
            # filter and Tunbridge Wells charities surface in London
            # searches. The researcher meant LONDON, not "London plus
            # all neighbouring counties." Stay literal: only obvious
            # variants of what the researcher actually wrote.
            instr = (
                "Return a JSON array of 3-10 lowercase UK geographic "
                "keywords. Include ONLY the regions the researcher "
                "named in their seed keywords, plus obvious aliases "
                "of those exact regions. Examples:\n"
                "  - 'london' -> ['london', 'greater london', "
                "'central london', 'north london', 'south london', "
                "'east london', 'west london']\n"
                "  - 'essex' -> ['essex', 'greater essex']\n"
                "  - 'manchester' -> ['manchester', 'greater "
                "manchester']\n\n"
                "DO NOT add neighbouring counties the researcher did "
                "not name. If the researcher said 'london or essex' "
                "return ONLY london and essex variants — DO NOT add "
                "kent, surrey, hertfordshire, suffolk, cambridgeshire, "
                "or any other county. Plain English only — no "
                "punctuation."
            )

        prompt = (
            f"You are helping build a UK charity-search filter for one candidate.\n\n"
            f"CANDIDATE BRIEF:\n{brief_text or '(no brief text provided)'}\n\n"
            f"SEED KEYWORDS the researcher typed: {seeds_clean}\n\n"
            f"{instr}\n\n"
            f"Output: ONLY a valid JSON array of strings, no prose, no markdown."
        )

        response = client.messages.create(
            model=fast_model(),
            max_tokens=600,
            messages=[{"role": "user", "content": prompt}],
        )
        text = "".join(
            block.text for block in response.content
            if getattr(block, "type", None) == "text"
        ).strip()

        # Be defensive about ```json fences if the model adds them.
        if text.startswith("```"):
            text = text.strip("`").lstrip("json").strip()

        import json
        words = json.loads(text)
        if not isinstance(words, list):
            raise ValueError("response not a list")
        # Dedup case-insensitively, preserving order
        out: list[str] = []
        seen: set[str] = set()
        # Start from researcher seeds so they're never dropped.
        for s in seeds_clean + [str(w) for w in words]:
            key = s.strip().lower()
            if key and key not in seen:
                seen.add(key)
                out.append(s.strip())
        return out
    except Exception:
        # ANY failure — fall back to the synonym-map expansion so
        # the researcher always gets a non-empty list.
        synonyms = _NAME_SYNONYMS if kind == "name" else _GEO_SYNONYMS
        return _expand_keywords(seeds_clean, synonyms)


def _kw_list_to_regex(keywords: list[str]) -> str:
    """Convert ['theatre', 'music', 'performing arts'] →
    `\\b(?:theatre|music|performing[\\s-]*arts)\\b`.

    - Whitespace inside a keyword becomes `[\\s-]*` so multi-word
      keywords match the same word with the space, with a hyphen,
      or fused into one word. Real bug this fixes: a researcher
      who typed "cyber security" was getting zero hits on charity
      descriptions that wrote "cybersecurity" (one word) or
      "cyber-security" (hyphenated) — both of which the previous
      `\\s+` regex rejected.
    - All other regex metacharacters are escaped — researchers don't
      write regex.
    - Empty list → an impossible-match regex (`$.^`) so missing
      keyword lists cleanly produce no matches rather than raising.
    """
    pieces = []
    for kw in keywords:
        kw = kw.strip().lower()
        if not kw:
            continue
        # `re.escape("cyber security")` → "cyber\\ security". Replace
        # the escaped space with `[\\s-]*` so "cyber security",
        # "cybersecurity", and "cyber-security" all match.
        escaped = re.escape(kw).replace(r"\ ", r"[\s-]*")
        pieces.append(escaped)
    if not pieces:
        return r"$.^"
    return rf"\b(?:{'|'.join(pieces)})\b"


def _slugify_id(value: str) -> str:
    """Turn 'Alex Smith' → 'alex-smith' (URL-safe candidate ID)."""
    s = value.strip().lower()
    s = re.sub(r"[^a-z0-9]+", "-", s)
    return s.strip("-")


# -----------------------------------------------------------
# POST /api/candidates — create from form payload
# -----------------------------------------------------------

class _Fact(BaseModel):
    label: str
    value: str


class _Section(BaseModel):
    heading: str
    body: str


class _Classification(BaseModel):
    type: str  # "What" or "Who"
    code: int


class _CreatePayload(BaseModel):
    """Form payload for creating a candidate.

    Keyword lists (`*_keywords` fields) are arrays of plain English
    keywords — researchers don't write regex. The backend compiles
    them into `\\b(?:...)\\b` regex strings before storing.
    """

    # Identity / display
    id: Optional[str] = Field(
        default=None,
        description="URL slug. Auto-derived from `name` if omitted.",
    )
    name: str
    headline: str
    facts: list[_Fact] = Field(default_factory=list)
    sections: list[_Section] = Field(default_factory=list)

    # Task #138 — which organisation (cohort) this candidate belongs
    # to. If omitted, the column server_default "unassigned" applies
    # at the DB layer, so leaving this null lands the candidate in
    # the Unassigned bucket — matches the migration's backfill flow.
    organisation_id: Optional[str] = Field(
        default=None,
        description="Slug of the org this candidate belongs to. Omit -> Unassigned.",
    )

    # Unadvertised pipeline filter
    filter_name_keywords: list[str] = Field(
        default_factory=list,
        description="Charity name keywords for the unadvertised shortlist.",
    )
    filter_geo_keywords: list[str] = Field(
        default_factory=list,
        description="Geographic-area keywords (CC area_of_operation field).",
    )
    filter_classifications: list[_Classification] = Field(
        default_factory=list,
        description=(
            "Charity Commission classification codes to intersect (each "
            "{type, code}). Empty = skip the classification filter."
        ),
    )

    # Advertised pipeline geography
    reachable_keywords: list[str] = Field(
        default_factory=list,
        description="Places the candidate can serve from (passes geo filter).",
    )
    near_home_keywords: list[str] = Field(
        default_factory=list,
        description="Places that get a +1 'near home' scoring bonus.",
    )
    travel_city_keywords: list[str] = Field(
        default_factory=list,
        description="Cities the candidate will travel to for a +1 bonus.",
    )

    # Advertised pipeline scoring
    primary_cause_keywords: list[str] = Field(default_factory=list)
    primary_cause_label: str = "primary cause match"
    primary_cause_score: int = 5
    secondary_cause_keywords: list[str] = Field(default_factory=list)
    secondary_cause_label: str = "secondary interest match"
    secondary_cause_score: int = 2
    focus_keywords: list[str] = Field(default_factory=list)
    focus_label: str = "focus area match"
    focus_score: int = 3
    skill_keywords: list[str] = Field(default_factory=list)
    skill_max_bonus: int = 3

    # Hard exclusions
    avoid_role_titles: list[str] = Field(default_factory=list)


def _build_matcher_profile(payload: _CreatePayload) -> dict:
    """Convert the form payload into the matcher dict shape that
    main.py's built-in candidate dicts use. Same shape = the same
    matcher pipelines work without further code changes.
    """
    # Universal: pure-remote roles (place doesn't matter) — every
    # candidate gets the same pattern here.
    remote_only = r"\b(remote|online|virtual|anywhere)\b"

    return {
        "name": payload.name,
        "headline": payload.headline,
        "avoid_role_titles": [t.strip().lower() for t in payload.avoid_role_titles if t.strip()],
        "matcher": {
            "shortlist_filter": {
                # Auto-expand seed keywords via the synonym maps so a
                # researcher who types "arts" gets a wide filter
                # covering theatre/music/drama/ballet/etc — without
                # having to type all 25 terms by hand. See
                # `_NAME_SYNONYMS` / `_GEO_SYNONYMS` above.
                # LLM-based keyword expansion: send the brief prose +
                # seed keywords to Haiku, get back a domain-tailored
                # comprehensive list. Falls back to the local synonym
                # map on API/network errors so we ALWAYS produce a
                # non-empty filter. See `_expand_keywords_via_llm`.
                "name_keywords": _kw_list_to_regex(
                    _expand_keywords_via_llm(
                        payload.filter_name_keywords,
                        "name",
                        _brief_text_for_llm(payload),
                    )
                ),
                "geo_keywords": _kw_list_to_regex(
                    _expand_keywords_via_llm(
                        payload.filter_geo_keywords,
                        "geo",
                        _brief_text_for_llm(payload),
                    )
                ),
                "classifications": [c.model_dump() for c in payload.filter_classifications],
            },
            "geography": {
                "reachable": _kw_list_to_regex(payload.reachable_keywords),
                "remote_only": remote_only,
                "near_home": _kw_list_to_regex(payload.near_home_keywords),
                "travel_cities": _kw_list_to_regex(payload.travel_city_keywords),
            },
            "scoring": {
                "primary_cause": {
                    "pattern": _kw_list_to_regex(payload.primary_cause_keywords),
                    "score": payload.primary_cause_score,
                    "label": payload.primary_cause_label,
                },
                "secondary_cause": {
                    "pattern": _kw_list_to_regex(payload.secondary_cause_keywords),
                    "score": payload.secondary_cause_score,
                    "label": payload.secondary_cause_label,
                },
                "focus_area": {
                    "pattern": _kw_list_to_regex(payload.focus_keywords),
                    "score": payload.focus_score,
                    "label": payload.focus_label,
                },
                "skill_keywords": {
                    "pattern": _kw_list_to_regex(payload.skill_keywords),
                    "max_bonus": payload.skill_max_bonus,
                },
            },
        },
    }


@router.post("", status_code=status.HTTP_201_CREATED)
def create_candidate(
    payload: _CreatePayload,
    user: str = Depends(current_user),  # noqa: ARG001 — required for auth gate
    db: Session = Depends(get_db),
) -> dict:
    """Create a candidate from a form payload.

    The keyword lists are compiled into regex strings server-side so
    researchers don't have to know about regex. The result is stored
    in `matcher_profile_json` in the same shape as the in-memory
    main.py registry — so the matcher pipelines work for the new
    candidate without any code changes.
    """
    candidate_id = (payload.id or _slugify_id(payload.name)).lower()
    if not candidate_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Candidate name (or id) must contain at least one letter or digit.",
        )

    if db.get(Candidate, candidate_id) is not None:
        if payload.id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Candidate {candidate_id!r} already exists. Pick a different "
                    f"name or update the existing row directly."
                ),
            )
        # Ids are global but workspaces are private (4 Nov 2026): two
        # researchers can both add an "Alex Smith". Suffix instead of
        # 409, which would also reveal the other researcher's candidate.
        base, n = candidate_id[:60], 2
        while db.get(Candidate, f"{base}-{n}") is not None:
            n += 1
        candidate_id = f"{base}-{n}"

    matcher_profile = _build_matcher_profile(payload)

    # Task #138 — resolve organisation_id. Fall back to "unassigned"
    # if the form left it blank OR the requested org doesn't exist
    # (rather than 400-ing, which would block a researcher with a
    # typo in the org slug — Unassigned is recoverable).
    org_id = (payload.organisation_id or "unassigned").strip().lower()
    if visible_organisation(db, org_id, user) is None:
        org_id = "unassigned"

    candidate = Candidate(
        id=candidate_id,
        name=payload.name,
        headline=payload.headline,
        facts_json=[f.model_dump() for f in payload.facts],
        sections_json=[s.model_dump() for s in payload.sections],
        matches_csv_path=f"outputs/{candidate_id}_matches.csv",
        advertised_matches_csv_path=f"outputs/{candidate_id}_advertised_matches.csv",
        matcher_profile_json=matcher_profile,
        organisation_id=org_id,
        owner_email=norm(user),
        last_opened_at=datetime.now(timezone.utc),
    )
    db.add(candidate)
    db.commit()
    db.refresh(candidate)

    return {
        "id": candidate.id,
        "name": candidate.name,
        "headline": candidate.headline,
    }


# -----------------------------------------------------------
# PUT /api/candidates/{id} — edit existing candidate
# -----------------------------------------------------------

@router.put("/{candidate_id}")
def update_candidate(
    candidate_id: str,
    payload: _CreatePayload,
    user: str = Depends(current_user),  # noqa: ARG001 — required for auth gate
    db: Session = Depends(get_db),
) -> dict:
    """Update an existing candidate's brief and matcher profile.

    Frontend sends the same shape it sends for create — the form is
    reused in "edit mode", pre-populated with the current values. The
    backend overwrites the editable fields wholesale (idempotent: any
    field not changed in the form ends up persisted as the same value
    it was before).

    What's editable:
      - name, headline, facts, sections (the displayed brief)
      - matcher_profile_json (geography, scoring, avoid lists,
        classification filters)

    What's NOT editable:
      - id (URL slug — changing it would break bookmarks)
      - matches_csv_path / advertised_matches_csv_path (follow the
        slug convention; immovable without renaming the candidate)
      - created_at (audit trail)

    Archived rows can still be edited — that's deliberate, in case a
    researcher wants to clean up an archived brief before un-
    archiving / deleting. The frontend may choose to disable the
    edit form when archived; the backend doesn't enforce that.

    The `payload.id` field is ignored if present; the URL path is
    authoritative for the row to update.
    """
    candidate = visible_candidate(db, candidate_id, user)
    if candidate is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown candidate {candidate_id!r}.",
        )

    candidate.name = payload.name
    candidate.headline = payload.headline

    # Task #160 — preserve unknown legacy facts on re-save.
    #
    # The slim form (post-19-May-2026) only surfaces 4 fixed quick-fact
    # labels + Strict criteria. Older candidates (Casey, Robin, etc)
    # may have facts with custom labels — e.g. "Lives: London",
    # "Education", "Sector experience", "Personal notes" — that the
    # researcher created via the old wide form or via manual seed data.
    # Without this merge step those facts get silently wiped the first
    # time anyone hits Save on the edit form, because the slim form
    # doesn't send them in the `facts` payload.
    #
    # Strategy: any incoming fact wins (researcher just edited it).
    # For every fact in the existing row whose label (case-insensitive)
    # isn't in the incoming payload AND isn't a known
    # slim/legacy/migration label that the edit form deliberately
    # consolidates, keep it. This preserves "Lives: London" while
    # NOT resurrecting an "Interests / causes" entry the slim form
    # has already consolidated into "Causes / interests".
    KNOWN_SLIM_LABELS = {
        "causes / interests", "skills", "locations they want roles",
        "role titles to exclude", "strict criteria",
    }
    # Labels the frontend edit form actively migrates (concatenates
    # into one of the slim slots). Don't preserve these — they'd
    # duplicate data the researcher's slim entry already covers.
    KNOWN_LEGACY_LABELS = {
        "looking for", "interests / causes", "interests/causes",
        "brings", "lives in", "will travel to", "wider regions",
        "where they can attend", "avoid",
        # Strict-criteria synonyms (mirrors STRICT_LABELS in edit form).
        "must / must not", "must-haves", "must haves", "hard rules",
        "researcher requirements",
    }
    incoming_labels = {f.label.strip().lower() for f in payload.facts}
    existing_facts = list(candidate.facts_json or [])
    preserved = []
    for ef in existing_facts:
        label_lower = str(ef.get("label", "")).strip().lower()
        if not label_lower:
            continue
        if label_lower in incoming_labels:
            continue  # incoming version wins
        if label_lower in KNOWN_SLIM_LABELS:
            continue  # researcher cleared this slim field deliberately
        if label_lower in KNOWN_LEGACY_LABELS:
            continue  # consolidated into a slim slot by the edit form
        preserved.append(ef)

    merged_facts = [f.model_dump() for f in payload.facts] + preserved
    candidate.facts_json = merged_facts
    candidate.sections_json = [s.model_dump() for s in payload.sections]
    candidate.matcher_profile_json = _build_matcher_profile(payload)
    # `updated_at` is auto-bumped by SQLAlchemy's onupdate.
    if activity.counts_as_activity(candidate, user):
        candidate.last_opened_at = datetime.now(timezone.utc)

    db.commit()
    db.refresh(candidate)

    return {
        "id": candidate.id,
        "name": candidate.name,
        "headline": candidate.headline,
        "updated_at": candidate.updated_at.isoformat(),
    }


# -----------------------------------------------------------
# POST /api/candidates/{id}/archive — soft delete
# -----------------------------------------------------------

@router.post("/{candidate_id}/archive")
def archive_candidate(
    candidate_id: str,
    user: str = Depends(current_user),  # noqa: ARG001 — required for auth gate
    db: Session = Depends(get_db),
) -> dict:
    """Soft-archive the candidate.

    Sets `archived_at = now()`. The candidate stops appearing in the
    default candidates list; their detail page and matches still work
    (researchers may need to see the data before deciding whether to
    delete). Idempotent — archiving an already-archived row is a
    no-op that returns the existing timestamp.
    """
    candidate = visible_candidate(db, candidate_id, user)
    if candidate is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown candidate {candidate_id!r}.",
        )

    if candidate.archived_at is None:
        candidate.archived_at = datetime.now(timezone.utc)
        candidate.archived_reason = None  # archived by hand
        db.commit()
        db.refresh(candidate)

    # Kill any in-flight matcher subprocesses for this candidate.
    # Two cases handled:
    #   1) A per-candidate Re-score that the researcher started and
    #      then decided to archive — without this the Sonnet calls
    #      keep firing for the next ~30 minutes.
    #   2) A global refresh-all that's currently mid-scoring this
    #      candidate — the in-loop archive re-check in the wrapper
    #      already skips at the boundary between candidates, but if
    #      THIS candidate is the one currently being scored we want
    #      it stopped immediately, not after another 400 roles.
    # Same pattern as the per-candidate cancel endpoint (see
    # `cancel_advertised_refresh` for the original deployment).
    try:
        from app.matcher.process_kill import kill_matchers_for_candidate
        kill_matchers_for_candidate(candidate_id)
    except Exception:  # noqa: BLE001
        # Sweep failure shouldn't unwind the archive itself —
        # archived_at is committed, the worst case is the
        # subprocess keeps running for a few more roles until the
        # outer wrapper's archive re-check fires.
        logger = logging.getLogger(__name__)
        logger.exception(
            "Archive: failed to kill in-flight matchers for %s",
            candidate_id,
        )

    return {
        "id": candidate.id,
        "archived_at": candidate.archived_at.isoformat(),
    }


# -----------------------------------------------------------
# POST /api/candidates/{id}/unarchive — restore from archive
# -----------------------------------------------------------

@router.post("/{candidate_id}/unarchive")
def unarchive_candidate(
    candidate_id: str,
    user: str = Depends(current_user),  # noqa: ARG001 — required for auth gate
    db: Session = Depends(get_db),
) -> dict:
    """Restore an archived candidate to the active list.

    Clears `archived_at`. Idempotent — unarchiving an active row is
    a no-op.
    """
    candidate = visible_candidate(db, candidate_id, user)
    if candidate is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown candidate {candidate_id!r}.",
        )

    if candidate.archived_at is not None:
        candidate.archived_at = None
        candidate.archived_reason = None
        # Restoring counts as activity, so the clock starts again.
        candidate.last_opened_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(candidate)
        # Catch up on recruiter-website roles that arrived while archived.
        try:
            trigger_match_run(candidate_id, "advertised", BackgroundTasks(), user, db)
        except HTTPException:
            pass
        except Exception:  # noqa: BLE001 — restoring must never fail on this
            logging.getLogger(__name__).exception("Catch-up run failed for %s", candidate_id)

    return {
        "id": candidate.id,
        "archived_at": None,
    }


# -----------------------------------------------------------
# DELETE /api/candidates/{id} — hard delete (admin only)
# -----------------------------------------------------------

@router.delete("/{candidate_id}")
def delete_candidate(
    candidate_id: str,
    admin: str = Depends(current_admin),
    db: Session = Depends(get_db),
) -> dict:
    """Permanently delete a candidate and everything that depends on
    them. Admin allow-list gated; refuses to act on a non-archived
    candidate (must archive first as a deliberate confirmation step).

    Cascades:
      - matches table   (all rows with candidate_id=this)
      - match_runs      (all rows with candidate_id=this)
      - match_feedback  (all rows with candidate_id=this)
      - shortlist_items (all rows with candidate_id=this)
      - on-disk CSVs    (matches_csv_path + advertised_matches_csv_path
                         if they exist; ignored if missing)
      - candidate row itself
      - tombstone INSERT into `do_not_seed` so the lifespan-hook
        seed doesn't resurrect this candidate on the next deploy /
        restart. Without this insert, deleting one of the canonical
        built-in candidates (Robin, Casey) would silently come back
        on the next backend boot. Fix landed 19 May 2026 after the
        researcher reported Robin returning post-deploy.

    Match feedback's `match_id` FK is ON DELETE SET NULL, so deleting
    the matches first wouldn't cascade-delete the feedback rows; we
    explicitly delete the feedback rows here too. Order matters
    because of FK constraints — deletes propagate from leaf tables
    first.

    Returns a small audit dict so the frontend can show "Deleted X
    matches and Y feedback entries" rather than a vague "deleted".
    """
    candidate = db.get(Candidate, candidate_id)
    if candidate is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown candidate {candidate_id!r}.",
        )

    if candidate.archived_at is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Candidate {candidate_id!r} is active. Archive first "
                f"(POST /api/candidates/{candidate_id}/archive), then "
                f"delete from the archive."
            ),
        )

    # Shared with app/scripts/reset_all.py (3 Nov 2026). Also clears
    # shortlist_items, which this endpoint used to miss.
    counts, csv_paths = delete_candidate_cascade(db, candidate, actor=admin)
    db.commit()
    csvs_removed = remove_files(csv_paths)
    feedback_count = counts["match_feedback"]
    matches_count = counts["matches"]
    runs_count = counts["match_runs"]

    return {
        "id": candidate_id,
        "deleted": True,
        "tombstoned": True,
        "cascaded": {
            "matches": matches_count,
            "match_runs": runs_count,
            "match_feedback": feedback_count,
            "shortlist_items": counts["shortlist_items"],
            "csvs_removed": csvs_removed,
        },
    }


# -----------------------------------------------------------
# POST /api/candidates/{id}/match-runs/{type} — run a matcher
# -----------------------------------------------------------

_MATCHER_DIR = _PROJECT_ROOT / "backend" / "app" / "matcher"


def _resolve_advertised_scoring() -> tuple[list[str], int]:
    """Resolve the advertised matcher's scoring mode + subprocess
    timeout from the environment.

    Reads `ADVERTISED_SCORING_MODE`:
      - "keyword" (default) — regex scoring, free, ~2-5s per candidate.
      - "semantic"          — Sonnet semantic scoring, ~£3-5/first-pass
                              per candidate, then cached.

    Safety net: if "semantic" is requested but `ANTHROPIC_API_KEY`
    isn't set in the environment, we log a warning to stderr and
    fall back to keyword. A misconfigured deploy should NOT silently
    crash every refresh — better to ship the cheaper-but-working
    fallback and give ops visibility.

    Returns (extra_args, timeout_seconds).
        extra_args are the flags to add to `match_advertised.py`.
        timeout is what the subprocess.run call uses — keyword is
        microsecond-fast (120s plenty), semantic on a 200-role pool
        at ~0.7s/call ≈ 140s, so we bump to 600s with comfortable
        headroom. Cache hits drop subsequent runs back near zero.
    """
    mode = os.environ.get("ADVERTISED_SCORING_MODE", "keyword").strip().lower()
    if mode not in ("keyword", "semantic"):
        mode = "keyword"

    if mode == "semantic" and not os.environ.get("ANTHROPIC_API_KEY"):
        print(
            "WARNING: ADVERTISED_SCORING_MODE=semantic requested but no "
            "ANTHROPIC_API_KEY is set in the environment. Falling back to "
            "keyword scoring for this run.",
            file=sys.stderr,
        )
        mode = "keyword"

    if mode == "semantic":
        # 30-minute ceiling. Real-world Sonnet response times vary
        # 1-5s per role (network + model load + prompt complexity),
        # so 181 roles can legitimately take 10-15 minutes. The
        # original 600s ceiling timed Eoin's first big-pool run out
        # at "almost done"; bumping to 1800s gives generous headroom
        # without inviting genuinely-stuck runs to hang forever.
        # Subsequent runs are fast anyway — the cache covers
        # already-evaluated roles, so only new work pays for Sonnet.
        return (
            ["--scoring-mode", "semantic", "--evaluator-mode", "live"],
            1800,
        )
    return ["--scoring-mode", "keyword"], 120


def _spawn_matcher_subprocess(
    script: str,
    candidate_id: str,
    *,
    extra_args: Optional[list[str]] = None,
    wait: bool = False,
    timeout: Optional[float] = None,
) -> tuple[bool, str]:
    """Run a matcher script as a subprocess.

    Returns (succeeded, stderr_or_empty). When wait=False, returns
    immediately with succeeded=True if the process spawned cleanly
    (the script then runs in the background).

    Subprocess gets the project root + the matcher dir on PYTHONPATH
    so its relative-path imports (`from main import ...`) resolve
    AND the DB-fallback path inside main.get_candidate works.
    """
    cmd = [sys.executable, str(_MATCHER_DIR / script), "--candidate", candidate_id]
    if extra_args:
        cmd.extend(extra_args)

    env = os.environ.copy()
    # Make sure the matcher subprocess can:
    #  - import `from main import ...`     (matcher dir on path)
    #  - import `from app.db import ...`   (backend on path)
    pythonpath_parts = [
        str(_MATCHER_DIR),
        str(_PROJECT_ROOT / "backend"),
        env.get("PYTHONPATH", ""),
    ]
    env["PYTHONPATH"] = os.pathsep.join(p for p in pythonpath_parts if p)
    # Force the subprocess to use UTF-8 for its stdout/stderr. Without
    # this, Python on Windows defaults to the locale codepage (cp1252)
    # for captured pipes, which can't encode characters like the
    # progress arrow "→" the matcher prints in its banner — so the
    # subprocess crashes the moment it logs that line. UTF-8 handles
    # the full BMP and is what we'd want to see in any captured
    # output regardless.
    env["PYTHONIOENCODING"] = "utf-8"

    try:
        if wait:
            result = subprocess.run(
                cmd,
                cwd=_PROJECT_ROOT,
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout,
                encoding="utf-8",
                errors="replace",
            )
            if result.returncode != 0:
                return False, (result.stderr or result.stdout or "non-zero exit")
            return True, ""
        else:
            subprocess.Popen(
                cmd,
                cwd=_PROJECT_ROOT,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True, ""
    except FileNotFoundError as e:
        return False, f"Matcher script not found: {e}"
    except subprocess.TimeoutExpired:
        return False, f"Matcher exceeded timeout of {timeout}s"
    except Exception as e:  # noqa: BLE001 — surface anything else
        return False, f"{type(e).__name__}: {e}"


@router.post("/{candidate_id}/match-runs/{run_type}", status_code=status.HTTP_202_ACCEPTED)
def trigger_match_run(
    candidate_id: str,
    run_type: str,
    background_tasks: BackgroundTasks,  # noqa: ARG001 — reserved for future use
    user: str = Depends(current_user),  # noqa: ARG001 — required for auth gate
    db: Session = Depends(get_db),
) -> dict:
    """Trigger a matcher run for `candidate_id`.

    `run_type` is one of:
      - 'advertised': scrape-based filter+score over public job
        boards. Fast (~2s, no API spend). Runs synchronously and
        returns once done.
      - 'unadvertised': filter charity registers + scan websites +
        Claude evaluation. Slow (~25 min) and incurs API spend.
        Runs in the background — endpoint returns 202 immediately,
        the frontend polls the matches endpoint to see when the
        CSV materialises.
    """
    candidate = visible_candidate(db, candidate_id, user)
    if candidate is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown candidate {candidate_id!r}.",
        )

    # In-flight guard. Two researchers double-clicking Re-score on
    # the same candidate, or a researcher refreshing the browser and
    # clicking again before the previous run finished, would otherwise
    # spawn parallel duplicate subprocesses — both burn Sonnet calls
    # for the same answers, both race to write to the same status
    # file and the same eval cache. 409 Conflict makes the second
    # click a clean no-op rather than a silent cost doubling.
    #
    # The cancelled / failed / stale / completed states all count
    # as "not in flight" — those are terminal and a fresh trigger
    # is safe. Same goes for "no status file yet" (never run).
    #
    # Guard runs under _TRIGGER_LOCK + the unadvertised path writes
    # "queued" SYNCHRONOUSLY under the lock before releasing — closes
    # a TOCTOU race where two near-simultaneous requests could both
    # read "no in-flight status", both pass the guard, and both spawn
    # wrappers. The advertised path already pre-writes "queued" via
    # mark_started before Popen (line ~875) so adding the lock alone
    # is sufficient for that side; the unadvertised path didn't have
    # an equivalent pre-write, so this commit adds one inline.
    with _TRIGGER_LOCK:
        if run_type == "advertised":
            from app.matcher.advertised_run_status import (
                status_path_for as _adv_status_path_for,
            )
            _existing = _read_status_file(_adv_status_path_for(candidate_id))
            if _existing.get("status") in {"queued", "refreshing", "matching"} and not _is_stale(
                _existing, _STALE_ADVERTISED_RUN_AFTER_SECONDS
            ):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        f"An advertised run for {candidate_id!r} is already "
                        "in flight. Cancel it on the candidate page first, "
                        "or wait for it to finish."
                    ),
                )
        elif run_type == "unadvertised":
            from app.matcher.match_run_status import (
                mark_started as _un_mark_started,
            )
            from app.matcher.match_run_status import (
                status_path_for as _un_status_path_for,
            )
            _existing = _read_status_file(_un_status_path_for(candidate_id))
            # A run whose status hasn't moved for 30 minutes is dead
            # (most often a deploy restarted the server mid-run). The
            # page already shows it as interrupted, so it must not
            # block a fresh run (11 Nov 2026).
            if _existing.get("status") in {"queued", "filtering", "scanning"} and not _is_stale(
                _existing, _STALE_RUN_AFTER_SECONDS
            ):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        f"An unadvertised run for {candidate_id!r} is already "
                        "in flight. Cancel it on the candidate page first, "
                        "or wait for it to finish."
                    ),
                )
            # Claim the slot before releasing the lock. A concurrent
            # request that gets here while we're still holding the lock
            # will block; a request that arrives AFTER we release will
            # see status="queued" and 409 out. Without this pre-write
            # the wrapper subprocess's own mark_started races the
            # second concurrent trigger and we end up with two parallel
            # wrappers — the exact symptom that motivated this change.
            _un_mark_started(
                candidate_id,
                status="queued",
                stage_label="Starting Charity Websites match",
            )

    if run_type == "advertised":
        # Per-candidate advertised re-score. After M1.1.6 this is
        # SCORE-ONLY — no source refresh, no looping over other
        # candidates. Just runs `match_advertised --candidate {id}`
        # against whatever source CSVs are already on disk. Fast
        # (~2-5 seconds typical) because it's a pure scoring pass.
        #
        # Why this changed: the old "refresh every source + re-score
        # everyone" behaviour made every candidate edit expensive and
        # slow, and a single bad scraper could break refreshes for
        # everyone. Splitting along the natural seam (candidate-side
        # changes need scoring, source-side staleness needs scraping)
        # makes per-candidate refresh fast and robust, and concentrates
        # the slow scrape into an explicit "Refresh source data" action
        # on the candidates list page (POST /api/match-runs/
        # advertised/refresh-all).
        #
        # Per-candidate status only — no global status writes, since
        # this isn't a global event.
        #
        # Race-condition guard: write the status file SYNCHRONOUSLY
        # here before spawning the subprocess. Without this the
        # subprocess's cold-start (~150ms) leaves a window where the
        # frontend polls and reads the PREVIOUS run's "completed"
        # status, breaks out of its polling loop early, and redirects
        # the user to the detail page before the new scoring run has
        # even started. Pre-writing "queued" guarantees the first
        # frontend poll sees an in-flight status, so it correctly
        # waits for the new run's mark_completed.
        from app.matcher.advertised_run_status import mark_started
        mark_started(
            candidate_id,
            status="queued",
            stage_label="Starting re-score",
        )

        # Resolve scoring mode + timeout from env. Default keeps the
        # historical keyword path; flip ADVERTISED_SCORING_MODE=semantic
        # in the deploy environment to switch every refresh to Sonnet.
        scoring_args, scoring_timeout = _resolve_advertised_scoring()

        wrapper_cmd = f"""
import os, subprocess, sys, traceback
sys.path.insert(0, os.environ['MATCHER_DIR'])
sys.path.insert(0, os.environ['BACKEND_DIR'])
import advertised_run_status as status

cid = {candidate_id!r}

# Single canonical writer of pid — see match_run_status.mark_started
# for the race write-up.
status.mark_started(
    cid, status='matching',
    stage_label='Re-scoring matches against existing source data',
    pid=os.getpid(),
)

try:
    r = subprocess.run(
        [sys.executable, r'{_MATCHER_DIR / 'match_advertised.py'}',
         '--candidate', cid] + {scoring_args!r},
        cwd=r'{_PROJECT_ROOT}',
        timeout={scoring_timeout},
    )
    if r.returncode != 0:
        msg = (r.stderr or r.stdout or '').strip()[-2000:]
        status.mark_failed(
            cid,
            f'match_advertised exit {{r.returncode}} for {{cid}}\\n{{msg}}',
        )
        sys.exit(r.returncode)

    status.mark_completed(cid)
except Exception:
    status.mark_failed(cid, 'wrapper crashed:\\n' + traceback.format_exc())
    raise
""".strip()

        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join([
            str(_MATCHER_DIR),
            str(_PROJECT_ROOT / "backend"),
            env.get("PYTHONPATH", ""),
        ])
        env["PYTHONIOENCODING"] = "utf-8"
        env["MATCHER_DIR"] = str(_MATCHER_DIR)
        env["BACKEND_DIR"] = str(_PROJECT_ROOT / "backend")

        try:
            # Spawn in a fresh process group / new session so the
            # cancel endpoint can kill the whole tree (wrapper +
            # match_advertised + any grandchildren) by PID. On Windows
            # taskkill /T handles the tree via kernel parent-child
            # links so no special flags are needed.
            # Discard the Popen handle — pid is written by the wrapper
            # itself via os.getpid(). Single-writer pattern; see
            # match_run_status.mark_started for the race write-up.
            from app.matcher.process_kill import popen_process_group_kwargs
            subprocess.Popen(
                [sys.executable, "-c", wrapper_cmd],
                cwd=_PROJECT_ROOT,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                **popen_process_group_kwargs(),
            )
        except Exception as e:  # noqa: BLE001
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Failed to spawn advertised matcher: {type(e).__name__}: {e}",
            ) from e

        # No pid write here — the wrapper writes its own pid via
        # os.getpid() in its first mark_started call. Single-writer
        # pattern avoids the race that previously stranded cancel.
        # See match_run_status.mark_started for the full write-up.

        return {
            "status": "running",
            "type": "advertised",
            "mode": "score-only",
            "note": (
                "Re-scoring this candidate against the existing source "
                "data. Typically 2-5 seconds. To pull fresh listings "
                "from every source site, use Refresh source data on "
                "the candidates list page."
            ),
        }

    if run_type == "unadvertised":
        # Two-stage pipeline: filter the registers down to a per-
        # candidate shortlist, then scan + Claude-evaluate that
        # shortlist. Both stages run fire-and-forget; the frontend
        # polls the status endpoint below to render a progress bar
        # and to know when the CSV's ready.
        #
        # The wrapper script runs filter_charities then match_charities
        # in sequence. If filter_charities fails, the wrapper marks
        # the run failed (with the script's stderr) and exits before
        # match_charities is touched. match_charities itself wraps its
        # own main() in try/except + mark_failed for any crash that
        # happens during its own run.
        # Multi-line wrapper script. Captures filter_charities stderr
        # so any crash leaves a useful error message in the status
        # file for the frontend to surface — "exit 1" alone is
        # diagnostic-hostile.
        wrapper_cmd = f"""
import os, subprocess, sys, traceback
sys.path.insert(0, os.environ['MATCHER_DIR'])
from match_run_status import mark_failed, mark_started

cid = {candidate_id!r}
# Pass our own pid here so we're the SINGLE canonical writer of the
# pid field. The API trigger doesn't race-write pid anymore (that
# raced with this mark_started on Windows, leading to a status file
# with no pid → cancel couldn't kill anything → matcher kept burning
# money while UI bounced between "cancelled" and "running"). See
# match_run_status.mark_started for the full write-up.
mark_started(cid, status='queued', stage_label='Starting Charity Websites match',
             pid=os.getpid())

try:
    r1 = subprocess.run(
        [sys.executable, r'{_MATCHER_DIR / 'filter_charities.py'}',
         '--candidate', cid],
        cwd=r'{_PROJECT_ROOT}',
    )
    if r1.returncode:
        # Surface stderr (or stdout if stderr was empty) — the
        # actual exception traceback lives there. Truncate so a
        # huge dump doesn't bloat the status JSON.
        msg = (r1.stderr or r1.stdout or '').strip()[-4000:]
        mark_failed(cid, f'filter_charities exit {{r1.returncode}}\\n{{msg}}')
        sys.exit(r1.returncode)

    r2 = subprocess.run(
        [sys.executable, r'{_MATCHER_DIR / 'match_charities.py'}',
         '--candidate', cid, '--mode', 'live'],
        cwd=r'{_PROJECT_ROOT}',
    )
    if r2.returncode:
        msg = (r2.stderr or r2.stdout or '').strip()[-4000:]
        mark_failed(cid, f'match_charities exit {{r2.returncode}}\\n{{msg}}')
        sys.exit(r2.returncode)
except Exception:
    mark_failed(cid, 'wrapper crashed:\\n' + traceback.format_exc())
    raise
""".strip()

        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join([
            str(_MATCHER_DIR),
            str(_PROJECT_ROOT / "backend"),
            env.get("PYTHONPATH", ""),
        ])
        # Same UTF-8 forcing as the wait-mode path — even though we
        # discard stdout/stderr below, the subprocess itself still
        # encodes its writes against `sys.stdout.encoding` and would
        # crash on '→' under cp1252 before the bytes ever reach the
        # discard sink.
        env["PYTHONIOENCODING"] = "utf-8"
        # Wrapper script imports match_run_status at runtime (so the
        # initial "queued" status flips on instantly even before the
        # filter subprocess starts). Pass the matcher dir as an env
        # var so the wrapper's `sys.path.insert` resolves regardless
        # of cwd.
        env["MATCHER_DIR"] = str(_MATCHER_DIR)
        try:
            # New process group / session for the cancel-by-PID-tree
            # logic — see the advertised path above for rationale.
            # Discard the Popen handle (return value unused) — pid is
            # written by the wrapper itself via os.getpid(), not from
            # here, to avoid the trigger/wrapper write race.
            from app.matcher.process_kill import popen_process_group_kwargs
            subprocess.Popen(
                [sys.executable, "-c", wrapper_cmd],
                cwd=_PROJECT_ROOT,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                **popen_process_group_kwargs(),
            )
        except Exception as e:  # noqa: BLE001
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Failed to spawn unadvertised matcher: {type(e).__name__}: {e}",
            ) from e

        # Don't race-write the pid here — the wrapper subprocess writes
        # its own pid via os.getpid() inside its first mark_started call
        # (see wrapper_cmd above). Single-writer pattern avoids the
        # Windows file-lock race where both we and the wrapper read the
        # status file empty at the same time and the wrapper's write
        # ends up clobbering ours (or vice-versa), leaving pid=null in
        # the file and making cancel useless.

        return {
            "status": "running",
            "type": "unadvertised",
            "note": (
                "Reading charity websites in the background. "
                "Results appear here when it's done."
            ),
        }

    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail=f"Unknown run_type {run_type!r}. Use 'advertised' or 'unadvertised'.",
    )


# -----------------------------------------------------------
# POST /api/candidates/{id}/match-runs/{type}/cancel — abort a run
# -----------------------------------------------------------
#
# Why this exists: researchers need a cheap way to verify the
# button wiring works without paying for a full Sonnet run. Click
# Re-score, see it start, click Cancel, see it stop — ~1p spent
# instead of £0.30-£1.50. Also useful in real life when someone
# realises they kicked off a run they didn't want.
#
# How it works:
#   1. Read the per-candidate status file for the run-type.
#   2. Pull the `pid` we recorded when the wrapper was spawned.
#   3. Cross-platform tree-kill (taskkill /T on Windows, killpg
#      on POSIX) — kills the wrapper AND its match_* child AND
#      any grandchildren in flight.
#   4. Mark the status as "cancelled" so the frontend stops
#      showing the progress bar and renders a clean "Cancelled"
#      state instead.
#
# Tolerant of "already done" — if the run finished before the
# user pressed Cancel, the PID is gone (we cleared it on
# mark_completed/mark_failed) and the kill silently no-ops.
# We still write mark_cancelled so the UI knows.


def _is_stale(payload: dict, threshold_seconds: int) -> bool:
    """True when a status file's updated_at is older than the threshold
    (same rule the status endpoints use to show "interrupted")."""
    try:
        updated_at = datetime.fromisoformat(payload["updated_at"])
        return (datetime.now(timezone.utc) - updated_at).total_seconds() > threshold_seconds
    except (KeyError, TypeError, ValueError):
        return False


def _read_status_file(path: Path) -> dict:
    """Load a per-candidate status JSON, returning {} if missing or
    corrupt. Cancel must be tolerant of any state."""
    if not path.exists():
        return {}
    try:
        with path.open(encoding="utf-8") as fh:
            import json as _json
            return _json.load(fh)
    except Exception:
        return {}


@router.get("/{candidate_id}/match-runs/unadvertised/preview")
def preview_unadvertised_run(
    candidate_id: str,
    user: str = Depends(current_user),  # noqa: ARG001 — required for auth gate
    db: Session = Depends(get_db),
) -> dict:
    """Preview the Charity Websites pipeline before triggering a real run.

    Returns the count of charities that would be scored — so the
    frontend can show the researcher "this will scan N charities"
    BEFORE they click Score, with a nudge to tighten the brief if N
    is at the truncation cap.

    Task #134 (21 May 2026, the £20-Sonnet-runaway followup): without
    this preview, researchers had no way to know whether a candidate's
    brief was tight enough until AFTER the matcher had spent £30-50.
    The preview re-uses the same SQL query that filter_charities runs
    at the start of every real run, so the count is exact (~5s
    response time, no Sonnet calls, no CSV writes).

    Returns:
      {
        "shortlist_size_before_truncation": int,  # raw count from SQL
        "shortlist_size_after_truncation": int,   # min(raw, MAX)
        "max_size": int,                          # current MAX_SHORTLIST_SIZE
        "would_truncate": bool,                   # raw > MAX
      }

    Frontend uses these to render either:
      - "Score N charities" (raw <= MAX, normal case)
      - "Your brief matches X charities — we'll scan the top MAX by
        relevance. Tightening surfaces higher-quality matches."
        (raw > MAX, prompts the researcher to narrow the brief)
    """
    candidate = visible_candidate(db, candidate_id, user)
    if candidate is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown candidate {candidate_id!r}.",
        )

    profile = candidate.matcher_profile_json or {}
    matcher_block = profile.get("matcher", {})
    shortlist_filter = matcher_block.get("shortlist_filter", {})
    name_keywords = shortlist_filter.get("name_keywords")
    geo_keywords = shortlist_filter.get("geo_keywords")
    classifications = shortlist_filter.get("classifications") or []

    if not name_keywords or not geo_keywords:
        # Candidate hasn't got a fully-configured matcher profile yet
        # (mid-onboarding, partial save, etc.). Don't pretend to know
        # a count — return null so the frontend renders an explanatory
        # state instead of a misleading "0".
        return {
            "shortlist_size_before_truncation": None,
            "shortlist_size_after_truncation": None,
            "max_size": None,
            "would_truncate": False,
            "reason": "incomplete_matcher_profile",
        }

    import re as _re
    import sys as _sys
    from pathlib import Path as _Path

    _matcher_dir = _Path(__file__).resolve().parent.parent.parent / "app" / "matcher"
    if str(_matcher_dir) not in _sys.path:
        _sys.path.insert(0, str(_matcher_dir))

    from charity_register_sql import query_ccew_named_shortlist
    from filter_charities import MAX_SHORTLIST_SIZE

    name_re = _re.compile(name_keywords, _re.IGNORECASE)
    geo_re = _re.compile(geo_keywords, _re.IGNORECASE)

    rows = query_ccew_named_shortlist(
        name_regex=name_re,
        geo_regex=geo_re,
        classifications=classifications,
        register_source="CCEW",
    )
    raw_count = len(rows)
    capped_count = min(raw_count, MAX_SHORTLIST_SIZE)

    return {
        "shortlist_size_before_truncation": raw_count,
        "shortlist_size_after_truncation": capped_count,
        "max_size": MAX_SHORTLIST_SIZE,
        "would_truncate": raw_count > MAX_SHORTLIST_SIZE,
    }


@router.post("/{candidate_id}/match-runs/{run_type}/cancel")
def cancel_match_run(
    candidate_id: str,
    run_type: str,
    user: str = Depends(current_user),  # noqa: ARG001 — required for auth gate
    db: Session = Depends(get_db),
) -> dict:
    """Cancel an in-flight matcher subprocess for `candidate_id`.

    Safe to call when no run is in flight — the kill is best-effort
    and the status file always ends up marked "cancelled".
    """
    candidate = visible_candidate(db, candidate_id, user)
    if candidate is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown candidate {candidate_id!r}.",
        )

    # After taskkill we need a brief pause before writing "cancelled"
    # to the status file. Reason: if Cancel was clicked before the
    # subprocess fully booted, the kill signal lands while the
    # wrapper is still partway through executing `mark_started`. The
    # wrapper completes that write AFTER our mark_cancelled write —
    # and overwrites our "cancelled" with "queued", bouncing the
    # frontend back to the running view. 250ms is enough for Windows
    # to actually terminate the process and for any in-flight write
    # to land, so our mark_cancelled becomes the genuinely-last write.
    # Exact symptom Eoin hit on 12 May 2026: "Cancelled" banner
    # flashes for half a second then snaps back to running.
    import time as _time

    from app.matcher.process_kill import (
        kill_matchers_for_candidate,
        kill_process_tree,
    )
    _POST_KILL_SETTLE_S = 0.25
    # How many times to re-write "cancelled" after the kill, and how
    # long to sleep between re-writes. Repeating the write defeats
    # the "dying-subprocess-overwrites-cancelled" race we kept losing:
    # taskkill on Windows returns immediately but the actual process
    # termination takes 100-500ms, during which a child matcher can
    # call mark_started("filtering") AFTER our single mark_cancelled
    # write, leaving the file frozen on "filtering" and the UI stuck
    # on the running view forever. By re-writing "cancelled" every
    # 150ms for ~2s, any straggler write gets drowned out by our
    # next write — once the matcher process is genuinely dead it
    # writes nothing else and our "cancelled" sticks.
    _CANCELLED_REWRITE_PASSES = 12
    _CANCELLED_REWRITE_INTERVAL_S = 0.15

    def _persist_cancelled(mark_cancelled_fn) -> None:
        """Write 'cancelled' repeatedly so straggler writes from dying
        subprocesses can't leave the file in an in-flight state."""
        for _ in range(_CANCELLED_REWRITE_PASSES):
            mark_cancelled_fn(candidate_id)
            _time.sleep(_CANCELLED_REWRITE_INTERVAL_S)

    if run_type == "advertised":
        from app.matcher.advertised_run_status import (
            mark_cancelled,
            status_path_for,
        )
        status_payload = _read_status_file(status_path_for(candidate_id))
        pid = status_payload.get("pid")
        # Two-pass kill: PID-based tree-kill for the happy case
        # (single wrapper), then a command-line sweep to catch any
        # zombies whose pids aren't in the status file anymore (e.g.
        # double-click spawned two wrappers, only one's pid stuck).
        if isinstance(pid, int) and pid > 0:
            kill_process_tree(pid)
        swept = kill_matchers_for_candidate(candidate_id)
        if (isinstance(pid, int) and pid > 0) or swept:
            _time.sleep(_POST_KILL_SETTLE_S)
        _persist_cancelled(mark_cancelled)
        return {
            "status": "cancelled",
            "type": "advertised",
            "pid": pid,
            "swept_pids": swept,
        }

    if run_type == "unadvertised":
        from app.matcher.match_run_status import (
            mark_cancelled,
            status_path_for,
        )
        status_payload = _read_status_file(status_path_for(candidate_id))
        pid = status_payload.get("pid")
        if isinstance(pid, int) and pid > 0:
            kill_process_tree(pid)
        swept = kill_matchers_for_candidate(candidate_id)
        if (isinstance(pid, int) and pid > 0) or swept:
            _time.sleep(_POST_KILL_SETTLE_S)
        _persist_cancelled(mark_cancelled)
        return {
            "status": "cancelled",
            "type": "unadvertised",
            "pid": pid,
            "swept_pids": swept,
        }

    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail=f"Unknown run_type {run_type!r}. Use 'advertised' or 'unadvertised'.",
    )


# -----------------------------------------------------------
# GET /api/candidates/{id}/match-runs/unadvertised/status
# -----------------------------------------------------------

# How long since the last update before we treat a "running" status
# as stale (matcher subprocess presumably died, e.g. uvicorn was
# Ctrl+C'd mid-run). The matcher writes status every 5 charities so
# even on the slowest scan it should refresh every ~30s; 30 minutes
# is a generous safety net.
_STALE_RUN_AFTER_SECONDS = 30 * 60


def _status_path_for(candidate_id: str) -> Path:
    """Mirror of match_run_status.status_path_for, replicated here so
    the API doesn't need to import from the matcher package."""
    return _PROJECT_ROOT / "outputs" / f"{candidate_id}_match_run_status.json"


@router.get("/{candidate_id}/match-runs/unadvertised/status")
def get_unadvertised_status(
    candidate_id: str,
    user: str = Depends(current_user),  # noqa: ARG001 — required for auth gate
    db: Session = Depends(get_db),
) -> dict:
    """Return the current status of the candidate's unadvertised run.

    Reads the JSON file the matcher subprocess writes via
    `match_run_status.write_status`. The frontend polls this every
    ~15 seconds while a run is in progress so the progress bar
    updates without holding open a long-running HTTP connection.

    Status mappings:
      - 200 with `{"status": "queued" | "filtering" | "scanning" |
        "completed" | "failed", ...}` — normal cases
      - 200 with `{"status": "stale", ...}` — file exists but the
        last update is > 30 minutes old; matcher process probably
        died. Frontend should surface this as a failure.
      - 404 — no status file ever written; either no run has been
        triggered or the file was deleted.
    """
    candidate = visible_candidate(db, candidate_id, user)
    if candidate is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown candidate {candidate_id!r}.",
        )

    path = _status_path_for(candidate_id)
    if not path.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No match run has been started for {candidate_id!r}.",
        )

    try:
        with path.open(encoding="utf-8") as fh:
            payload = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Status file unreadable: {type(exc).__name__}: {exc}",
        ) from exc

    # Stale-run detection — promote any "running"-like state to
    # "stale" if the updated_at timestamp is too old.
    in_flight_states = {"queued", "filtering", "scanning"}
    if payload.get("status") in in_flight_states:
        try:
            updated_at = datetime.fromisoformat(payload["updated_at"])
            age_seconds = (datetime.now(timezone.utc) - updated_at).total_seconds()
            if age_seconds > _STALE_RUN_AFTER_SECONDS:
                payload["status"] = "stale"
                payload["stale_after_seconds"] = int(age_seconds)
        except (KeyError, ValueError):
            # Missing / malformed timestamp — leave alone.
            pass

    return payload


# -----------------------------------------------------------
# GET /api/candidates/{id}/cache-stats — pre-flight for Re-run UX
# -----------------------------------------------------------
#
# Built after Eoin almost spent £15 on a Re-run he thought would be
# cheap (the v2 cache migration had reset the cache state, but the
# Re-run confirm dialog didn't know that). This endpoint surfaces
# the actual cache fill for a (candidate, brief) so the dialog can
# tell the researcher "847 entries cached, ~£0.50 estimated" vs
# "0 entries cached, ~£12 estimated" BEFORE they commit.
#
# Scoped to unadvertised for now — that's where the surprise-spend
# risk lives because each click is ~£12 cold-cache. Advertised
# follows the same pattern but per-candidate cost is so much lower
# (£3-5) that the dialog isn't as essential.

@router.get("/{candidate_id}/cache-stats")
def get_cache_stats(
    candidate_id: str,
    type: str = Query("unadvertised", description="'unadvertised' or 'advertised'."),
    user: str = Depends(current_user),  # noqa: ARG001 — auth gate
    db: Session = Depends(get_db),
) -> dict:
    """Return cache fill stats for the (candidate, brief) the Re-run
    button would target.

    Shape:
        {
          "cached_count":   int,       # entries in the v2 cache for
                                       # this (candidate, brief)
          "estimated_total": int|null, # rough upper bound of charities
                                       # to scan, from the last run's
                                       # summary if known, else null
          "estimated_misses": int,     # max(0, total - cached) —
                                       # how many we'd expect to pay
                                       # Sonnet for on a Re-run
          "estimated_cost_gbp": float, # estimated_misses × per-call
                                       # cost, GBP inc VAT
        }

    The cached_count is an UPPER BOUND on hits — the actual hit rate
    on a Re-run depends on how much charity-website content has
    changed since each entry was cached. If a charity's site changed,
    content_hash differs, cache miss. Realistic hit rate on cached
    entries: ~80-95%.

    Frontend should treat the figures as "honest estimate" not "exact".
    Researcher sees the range and decides whether to click. Worst-case
    Eoin's £15-surprise scenario can't happen again.
    """
    candidate = visible_candidate(db, candidate_id, user)
    if candidate is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown candidate {candidate_id!r}.",
        )

    if type not in ("unadvertised", "advertised"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unknown type {type!r}. Use 'unadvertised' or 'advertised'.",
        )

    # Lazy import — matcher modules aren't on the API's normal import
    # path, and pulling them in only when this endpoint is hit keeps
    # the dependency edge minimal.
    import sqlite3
    import sys as _sys
    matcher_dir = _PROJECT_ROOT / "backend" / "app" / "matcher"
    if str(matcher_dir) not in _sys.path:
        _sys.path.insert(0, str(matcher_dir))
    from main import get_candidate

    # Compute the brief hash the matcher will use. The unadvertised
    # cache (eval_cache.py v2) hashes the candidate dict that comes
    # from main.get_candidate(). Same path the matcher takes — if it
    # ever changes, this endpoint and the matcher will stay in sync.
    try:
        candidate_dict = get_candidate(candidate_id)
    except Exception:  # noqa: BLE001
        candidate_dict = None

    if candidate_dict is None:
        return {
            "cached_count": 0,
            "estimated_total": None,
            "estimated_misses": None,
            "estimated_cost_gbp": None,
            "note": "Candidate not found in matcher registry — first run will be cold cache.",
        }

    if type == "unadvertised":
        from eval_cache import DEFAULT_CACHE_PATH, hash_brief
        cache_path = DEFAULT_CACHE_PATH
        table = "eval_cache_v2"
    else:
        from advertised_eval_cache import DEFAULT_CACHE_PATH, hash_brief
        cache_path = DEFAULT_CACHE_PATH
        table = "advertised_eval_cache"

    brief_hash = hash_brief(candidate_dict)

    cached_count = 0
    if cache_path.exists():
        try:
            with sqlite3.connect(cache_path) as conn:
                cur = conn.execute(
                    f"SELECT COUNT(*) FROM {table} "
                    "WHERE candidate_id = ? AND brief_hash = ?",
                    (candidate_id, brief_hash),
                )
                cached_count = cur.fetchone()[0]
        except sqlite3.Error:
            # Corrupt cache, missing table, etc. — treat as no
            # cache rather than 500.
            cached_count = 0

    # Estimated total from the most recent match run summary. For
    # unadvertised this is the total charities scanned; for advertised
    # it's the eligible-after-hard-filters count. Pulled from the
    # matches API's persistent record so the figure survives across
    # API restarts.
    estimated_total = _estimated_charity_pool_size(db, candidate_id, type)

    # Per-call cost: ~£0.012 inc VAT on Sonnet 4.6 for our prompt shape;
    # Sonnet 5.5 (default from 3 Nov 2026) is a third cheaper, ~£0.008.
    # Estimated misses = max(0, total - cached).
    estimated_misses = (
        max(0, estimated_total - cached_count)
        if estimated_total is not None
        else None
    )
    per_call_gbp_inc_vat = 0.008
    estimated_cost_gbp = (
        round(estimated_misses * per_call_gbp_inc_vat, 2)
        if estimated_misses is not None
        else None
    )

    # Real typical cost of a charity-websites run, from the cost log
    # (11 Nov 2026), so the tab stops quoting a stale "roughly £15".
    typical_run_cost_gbp = None
    if type == "unadvertised":
        try:
            import sys as _sys

            _mdir = str(_PROJECT_ROOT / "backend" / "app" / "matcher")
            if _mdir not in _sys.path:
                _sys.path.insert(0, _mdir)
            from cost_tracker import USD_TO_GBP, typical_charity_run_usd

            usd = typical_charity_run_usd()
            if usd is not None:
                typical_run_cost_gbp = round(usd * USD_TO_GBP * 1.2, 2)
        except Exception:  # noqa: BLE001 — estimate only
            typical_run_cost_gbp = None

    return {
        "cached_count": cached_count,
        "estimated_total": estimated_total,
        "estimated_misses": estimated_misses,
        "estimated_cost_gbp": estimated_cost_gbp,
        "typical_run_cost_gbp": typical_run_cost_gbp,
    }


def _estimated_charity_pool_size(
    db: Session, candidate_id: str, type_: str,
) -> Optional[int]:
    """Best-effort guess at how many charities/roles a Re-run will
    scan.

    Two-tier lookup:

    1. Most recent match_runs row's total_charities (unadvertised)
       or total_evaluated (advertised). This is the authoritative
       "what did the previous run see" number.

    2. Fallback to COUNT(*) on the matches table for this
       (candidate, type). Catches backfilled MatchRun rows that
       pre-date the total_* columns being tracked — without this,
       the cache-stats endpoint returns null and the Re-run
       confirm dialog falls back to "cache state unknown" even
       for candidates with hundreds of matches on disk.

    None only when we have neither — genuinely a first run.
    """
    last_run = (
        db.query(MatchRun)
        .filter(MatchRun.candidate_id == candidate_id, MatchRun.mode == type_)
        .order_by(MatchRun.started_at.desc())
        .first()
    )
    if last_run is not None:
        # Unadvertised: total_charities = number of charities in the
        # shortlist. Advertised: total_evaluated = roles that passed
        # the hard filters and would get Sonnet-evaluated.
        recorded = (
            last_run.total_charities
            if type_ == "unadvertised"
            else last_run.total_evaluated
        )
        if recorded is not None:
            return recorded

    # Fallback: count matches rows. Cheap COUNT query, gives us a
    # useful number even when the MatchRun's tracked totals are NULL.
    fallback = (
        db.query(Match)
        .filter(Match.candidate_id == candidate_id, Match.match_type == type_)
        .count()
    )
    return fallback if fallback > 0 else None


# -----------------------------------------------------------
# GET /api/candidates/{id}/match-runs/advertised/status
# -----------------------------------------------------------

# Advertised runs occasionally take 4-5 minutes when Reach paginates
# through its full ~80 pages. Per-scraper timeout is 300 seconds; the
# stale threshold needs to comfortably exceed the longest single
# scraper's runtime (during which no status updates fire) without
# being so long that a genuinely hung wrapper goes unnoticed.
# 8 minutes = Reach's ~3 min + headroom + buffer for slow networks.
_STALE_ADVERTISED_RUN_AFTER_SECONDS = 8 * 60


def _advertised_status_path_for(candidate_id: str) -> Path:
    """Mirror of advertised_run_status.status_path_for, replicated
    here so the API doesn't need to import from the matcher package."""
    return _PROJECT_ROOT / "outputs" / f"{candidate_id}_advertised_run_status.json"


@router.get("/{candidate_id}/match-runs/advertised/status")
def get_advertised_status(
    candidate_id: str,
    user: str = Depends(current_user),  # noqa: ARG001 — required for auth gate
    db: Session = Depends(get_db),
) -> dict:
    """Return the current status of the candidate's advertised run.

    Reads the JSON file the wrapper subprocess writes via
    `advertised_run_status.write_status`. The frontend polls this
    every ~2 seconds while a run is in progress so the progress bar
    reflects real per-scraper progress.

    Status values:
      - "queued"     — wrapper just started, refresh hasn't begun
      - "refreshing" — running the source scrapers (with progress)
      - "matching"   — running match_advertised against fresh CSVs
      - "completed"  — run finished cleanly
      - "failed"     — wrapper or match_advertised crashed
      - "stale"      — running-like status with a >5 min old timestamp,
                       treat as failed
      - 404          — no run has ever been triggered for this candidate
    """
    candidate = visible_candidate(db, candidate_id, user)
    if candidate is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown candidate {candidate_id!r}.",
        )

    path = _advertised_status_path_for(candidate_id)
    if not path.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                f"No advertised run has been started for {candidate_id!r}."
            ),
        )

    try:
        with path.open(encoding="utf-8") as fh:
            payload = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Status file unreadable: {type(exc).__name__}: {exc}",
        ) from exc

    in_flight_states = {"queued", "refreshing", "matching"}
    if payload.get("status") in in_flight_states:
        try:
            updated_at = datetime.fromisoformat(payload["updated_at"])
            age_seconds = (datetime.now(timezone.utc) - updated_at).total_seconds()
            if age_seconds > _STALE_ADVERTISED_RUN_AFTER_SECONDS:
                payload["status"] = "stale"
                payload["stale_after_seconds"] = int(age_seconds)
        except (KeyError, ValueError):
            pass

    return payload


# -----------------------------------------------------------
# GET /api/match-runs/advertised/global-status
# -----------------------------------------------------------
#
# An advertised run is a SINGLE pipeline event — one scrape of all
# sources, then a re-score of every candidate. The per-candidate
# endpoint above pre-dates that mental model (it was written when
# "is anything running for this researcher" was the only question);
# this endpoint is the new global view used by:
#
#   - Each candidate's detail page (so navigating between candidates
#     mid-run shows the same progress bar everywhere)
#   - The candidates list page (so a slim banner can signal that a
#     refresh is in progress)
#
# Lives on a sibling router rather than under a candidate id because
# it isn't candidate-scoped.

_global_router = APIRouter(prefix="/api/match-runs", tags=["match-runs"])


@_global_router.get("/advertised/sources-freshness")
def get_advertised_sources_freshness(
    user: str = Depends(current_user),  # noqa: ARG001 — required for auth gate
) -> dict:
    """Return how stale the advertised source CSVs are.

    Used by the candidates list page to render a "Source data last
    refreshed: 2 hours ago" indicator next to the Refresh source data
    button so researchers know whether they need to hit it.

    Two timestamps to choose between:

      - global_status.last_successful_completed_at — written ONLY
        when a full refresh completes cleanly. Skipped on cancel
        and on failure. This is the trustworthy "everything's
        up to date" stamp.

      - Per-CSV mtime — touched whenever any individual scraper
        writes its output. A cancelled refresh that ran 2 of 7
        scrapers updates 2 mtimes, which would otherwise show
        "Sources refreshed just now" even though most sources
        are stale. Eoin caught this directly in a smoke test.

    We prefer the first when it's available. Fall back to the
    CSV mtime only as a backwards-compat shim for installations
    that have ever run a refresh but never since this field was
    introduced — they'll catch up on the next clean run.
    """
    # First-choice: the trustworthy "last fully-completed refresh" marker.
    from app.matcher.advertised_run_status import read_global_status
    global_status = read_global_status() or {}
    last_successful = global_status.get("last_successful_completed_at")
    last_outcome = global_status.get("status")
    # Treat null / in-flight statuses as "unknown" for outcome purposes —
    # the freshness display only cares about the most recent terminal
    # state.
    if last_outcome not in ("completed", "cancelled", "failed", "stale"):
        last_outcome = None

    if last_successful:
        return {
            "last_refreshed": last_successful,
            "last_outcome": last_outcome,
        }

    # Fallback: CSV mtime. Used for installs that haven't yet completed
    # a refresh since the new field shipped. Honest but imprecise — if
    # the most recent run was cancelled mid-flight, some CSVs got
    # touched but the overall refresh didn't succeed. We include
    # `last_outcome` so the frontend can render "Sources partially
    # refreshed (last refresh cancelled)" rather than the lie
    # "Sources refreshed just now".
    sources_dir = _PROJECT_ROOT / "outputs"
    latest_mtime: Optional[float] = None
    if sources_dir.exists():
        for p in sources_dir.glob("*_trustee_roles.csv"):
            try:
                m = p.stat().st_mtime
                if latest_mtime is None or m > latest_mtime:
                    latest_mtime = m
            except OSError:
                continue

    if latest_mtime is None:
        return {"last_refreshed": None, "last_outcome": last_outcome}
    return {
        "last_refreshed": datetime.fromtimestamp(
            latest_mtime, tz=timezone.utc,
        ).isoformat(),
        "last_outcome": last_outcome,
    }


@_global_router.post("/advertised/refresh-all", status_code=status.HTTP_202_ACCEPTED)
def trigger_advertised_refresh_all(
    user: str = Depends(current_user),  # noqa: ARG001 — required for auth gate
) -> dict:
    """Refresh every advertised source and re-score every candidate.

    The big slow path. Called from the "Refresh source data" button
    on the candidates list page. Two phases run in sequence:

      1. refresh_advertised_sources runs every registered scraper
         and writes per-source CSVs (~30-90 seconds typical).
      2. match_advertised re-scores every candidate against the
         freshly-refreshed source CSVs (~2 seconds per candidate,
         done sequentially).

    Per-candidate refresh (POST /api/candidates/{id}/match-runs/
    advertised) does NOT call this anymore — it's score-only against
    the existing CSVs. This endpoint is the explicit "go fetch new
    listings from the world" action.

    Writes the global advertised run-status file so anyone polling
    the global-status endpoint sees the progress (the candidates
    list page renders a banner; every candidate detail page renders
    its bar). No per-candidate file writes — this is a system-wide
    event.

    Fire-and-forget. Returns 202 immediately; the frontend polls
    /api/match-runs/advertised/global-status to render the bar.
    """
    # In-flight guard. Two researchers clicking Refresh source data
    # at the same time would otherwise spawn parallel duplicate
    # refresh-alls — both scrape every source (wasted bandwidth),
    # both score every candidate (doubled Sonnet spend across the
    # entire candidate list). Same cancel-then-retry pattern as
    # the per-candidate guard above.
    from app.matcher.advertised_run_status import (
        GLOBAL_STATUS_PATH,
        mark_global_started,
        read_global_status,
    )
    _ = GLOBAL_STATUS_PATH  # imported for the cancel endpoint below.

    # Trigger-lock guard (same pattern as fc556f7 for per-candidate
    # triggers). Without this, two concurrent POSTs can both read a
    # non-in-flight status, both pass the check, both call
    # mark_global_started, and both spawn wrappers — leading to two
    # wrappers fighting over the same scraper CSVs and a frozen
    # status file. Eoin hit this on 13 May 2026: clicked Refresh
    # source data, stuck on "Starting refresh" forever, WMI showed
    # two wrappers + two refresh subprocesses. The lock + synchronous
    # mark_global_started inside it makes the slot-claim atomic so
    # the second request sees "queued" and gets 409.
    with _TRIGGER_LOCK:
        _existing_global = read_global_status() or {}
        # Apply the same staleness rule the GET endpoint uses (the GET
        # mutates payload['status']='stale' in memory if updated_at is
        # older than _STALE_ADVERTISED_RUN_AFTER_SECONDS). Without this
        # check, a wrapper that died silently leaves "refreshing" in
        # the file forever, the GET endpoint correctly shows the banner
        # as not-in-flight, but the trigger endpoint reads the RAW
        # status and 409s every retry. Eoin hit this on 14 May 2026
        # after a hung scoring subprocess: banner hidden, refresh button
        # 409. Treat stale in-flight statuses as "not in flight" so the
        # retry path actually retries.
        _raw_status = _existing_global.get("status")
        _is_in_flight = _raw_status in {"queued", "refreshing", "matching"}
        if _is_in_flight:
            try:
                _updated_at = datetime.fromisoformat(_existing_global["updated_at"])
                _age = (datetime.now(timezone.utc) - _updated_at).total_seconds()
                if _age > _STALE_ADVERTISED_RUN_AFTER_SECONDS:
                    _is_in_flight = False
            except (KeyError, ValueError, TypeError):
                # Missing / malformed updated_at — treat as not-in-flight
                # so the retry path can recover rather than 409 forever.
                _is_in_flight = False
        if _is_in_flight:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "A global advertised refresh is already in flight. "
                    "Cancel it from the banner on the candidates list first, "
                    "or wait for it to finish."
                ),
            )
        # Synchronous slot-claim under the lock — once we write
        # "queued" the second concurrent request reads it and 409s.
        mark_global_started(status="queued", stage_label="Starting refresh")

    # Same env-var-controlled scoring resolution as the per-candidate
    # path. A semantic refresh-all is the expensive one — N candidates
    # × ~£3-5 first-pass each — so the cache being effective is what
    # makes daily refresh-alls affordable. After the first run for
    # each candidate the cache hit rate is essentially 100% on
    # unchanged briefs + unchanged role text, so steady-state cost
    # is a few pennies per day per candidate.
    scoring_args, scoring_timeout = _resolve_advertised_scoring()

    wrapper_cmd = f"""
import json, os, subprocess, sys, traceback
sys.path.insert(0, os.environ['MATCHER_DIR'])
sys.path.insert(0, os.environ['BACKEND_DIR'])
import advertised_run_status as status

# Mark the run as queued the moment we enter the wrapper, so the
# frontend's first poll sees a status row even before the refresh
# subprocess gets a chance to overwrite stage_label. Pass our pid
# here as the single canonical pid writer — see match_run_status
# mark_started for the race write-up.
status.mark_global_started(status='queued', stage_label='Starting refresh',
                           pid=os.getpid())

try:
    # Stage 1: refresh source CSVs. Scrapers are global — same
    # CSVs serve every candidate — so this runs ONCE per click
    # regardless of how many candidates we're then scoring.
    # The script writes per-scraper progress to a status file
    # under a synthetic candidate id so we can later resolve the
    # scrapers_done count without polluting any real candidate's
    # status.
    status_cid = '_refresh_all'
    r1 = subprocess.run(
        [sys.executable, r'{_MATCHER_DIR / 'refresh_advertised_sources.py'}',
         '--candidate', status_cid],
        cwd=r'{_PROJECT_ROOT}',
        timeout=1860,
    )

    # Read how many scraper steps the refresh just wrote into the
    # progress file (= number of currently-active scrapers).
    status_path = status.status_path_for(status_cid)
    scrapers_done = 7  # sensible default if status file's missing
    if status_path.exists():
        try:
            with status_path.open(encoding='utf-8') as fh:
                existing = json.load(fh)
            scrapers_done = existing.get('progress', {{}}).get('current', scrapers_done)
            # Bridge: copy the per-scraper progress over to the
            # global file so any page polling sees the same state.
            status.mark_global_progress(
                current=scrapers_done,
                total=existing.get('progress', {{}}).get('total', scrapers_done),
                stage_label='Source refresh complete; scoring candidates',
            )
        except Exception:
            pass

    # Stage 2: re-score every candidate against the freshly-refreshed
    # source CSVs. Cheap (~2s each), done sequentially in
    # alphabetical order. Archived candidates are excluded — the
    # refresh-all sources stay valid but spending Sonnet £ on a
    # researcher's archived candidate is pure waste.
    from app.db import get_sessionmaker
    from app.db.models import Candidate as CandidateModel
    SessionLocal = get_sessionmaker()
    # Candidates nobody has opened for 7 days are skipped too (27 Nov
    # 2026, app/core/activity.py): they catch up when next opened.
    from app.core.activity import refresh_candidate_ids
    with SessionLocal() as db:
        all_cids = refresh_candidate_ids(db)

    total_steps = scrapers_done + len(all_cids)

    for i, this_cid in enumerate(all_cids):
        # In-loop archive re-check: a researcher can archive a
        # candidate mid-refresh-all (e.g. they realise it's the
        # wrong brief and don't want £2 of Sonnet spent on it).
        # We re-query the DB before scoring each candidate so the
        # archive takes effect immediately — without this, a long
        # refresh-all that's currently on Fiona but will reach
        # Robin in 5 minutes keeps going for Robin even after
        # he's archived.
        with SessionLocal() as db_check:
            row_check = (
                db_check.query(CandidateModel.archived_at)
                .filter(CandidateModel.id == this_cid)
                .first()
            )
            if row_check is None or row_check[0] is not None:
                step_n = scrapers_done + i + 1
                status.mark_global_progress(
                    current=step_n,
                    total=total_steps,
                    stage_label=f'Skipped {{this_cid}} (archived)',
                )
                continue

        step_n = scrapers_done + i + 1
        status.mark_global_progress(
            current=step_n - 1,
            total=total_steps,
            current_candidate=this_cid,
            stage_label=f'Scoring matches for {{this_cid}}',
        )

        # No subprocess timeout. As the candidate pool grows (researcher
        # adds 5/10/20 more candidates), per-candidate scoring against
        # 400+ roles can legitimately take 30-60 minutes when the cache
        # is cold. A 30-min ceiling killed Casey at 435/478 roles on
        # 14 May 2026, which then bubbled TimeoutExpired up and stopped
        # John + Robin from ever starting. Better to trust the
        # Cancel button to kill a genuinely-stuck process than to set
        # an arbitrary ceiling that scales worse than the candidate
        # pool. The per-role progress mirror writes to the global
        # status file every few seconds so the researcher always sees
        # forward motion in the banner.
        try:
            r2 = subprocess.run(
                [sys.executable, r'{_MATCHER_DIR / 'match_advertised.py'}',
                 '--candidate', this_cid] + {scoring_args!r},
                cwd=r'{_PROJECT_ROOT}',
                        timeout=None,
            )
        except subprocess.TimeoutExpired:
            # Defensive: timeout=None means this can't fire, but if a
            # future maintainer puts a number back, catch it per-
            # candidate rather than killing the whole refresh-all.
            status.mark_global_progress(
                current=step_n,
                total=total_steps,
                stage_label=f'Skipped {{this_cid}} (scoring timed out)',
            )
            continue
        except Exception:  # noqa: BLE001
            # subprocess.run can also raise OSError / FileNotFoundError
            # etc. Same defensive handling — one candidate exploding
            # shouldn't take the whole batch down.
            status.mark_global_progress(
                current=step_n,
                total=total_steps,
                stage_label=f'Skipped {{this_cid}} (scoring crashed)',
            )
            continue

        if r2.returncode != 0:
            # One candidate failing shouldn't stop the others; the
            # global status's stage_label keeps advancing rather than
            # marking the whole run failed.
            status.mark_global_progress(
                current=step_n,
                total=total_steps,
                stage_label=f'Skipped {{this_cid}} (scoring failed)',
            )
            continue

        status.mark_global_progress(current=step_n, total=total_steps)

    # Bar to 100% on success.
    status.mark_global_completed()
except Exception:
    status.mark_global_failed('wrapper crashed:\\n' + traceback.format_exc())
    raise
""".strip()

    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join([
        str(_MATCHER_DIR),
        str(_PROJECT_ROOT / "backend"),
        env.get("PYTHONPATH", ""),
    ])
    env["PYTHONIOENCODING"] = "utf-8"
    env["MATCHER_DIR"] = str(_MATCHER_DIR)
    env["BACKEND_DIR"] = str(_PROJECT_ROOT / "backend")
    # Flag for match_advertised subprocesses spawned inside the
    # wrapper: when set, they mirror per-role progress to the global
    # status file too. Without this the global file's updated_at
    # goes stale during long per-candidate scoring runs (>8 min),
    # the API runtime-promotes to "stale", and the banner disappears
    # mid-refresh. The flag inherits via env into the wrapper, and
    # the wrapper's subprocess.run inherits its env by default into
    # match_advertised — so we just set it once here.
    env["TM_GLOBAL_REFRESH"] = "1"

    try:
        # New process group / session so the cancel endpoint below can
        # kill the whole tree (this wrapper + the refresh_advertised
        # subprocess + each per-candidate match_advertised subprocess
        # the wrapper spawns sequentially). On Windows taskkill /T
        # walks the kernel parent-child tree; on POSIX we need
        # start_new_session=True so killpg doesn't take uvicorn
        # down with the global refresh.
        from app.matcher.process_kill import popen_process_group_kwargs
        # Discard the Popen handle — pid is written by the wrapper
        # itself via os.getpid() inside its first mark_global_started
        # call. Single-writer pattern; see match_run_status write-up.
        subprocess.Popen(
            [sys.executable, "-c", wrapper_cmd],
            cwd=_PROJECT_ROOT,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **popen_process_group_kwargs(),
        )
    except Exception as e:  # noqa: BLE001
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                f"Failed to spawn advertised refresh-all: "
                f"{type(e).__name__}: {e}"
            ),
        ) from e

    # No pid write here — the wrapper writes its own pid via
    # os.getpid() inside its first mark_global_started call.
    # Single-writer pattern — see match_run_status.mark_started.

    return {
        "status": "running",
        "mode": "refresh-all",
        "note": (
            "Refreshing every advertised source, then re-scoring every "
            "candidate. Typically 3-5 minutes total. Poll /api/match-"
            "runs/advertised/global-status for progress."
        ),
    }


# -----------------------------------------------------------
# POST /api/match-runs/advertised/refresh-all/cancel — abort the
# global refresh-all (sources + every candidate's re-score)
# -----------------------------------------------------------
#
# This is the higher-cost cancel — the global refresh sequentially
# runs match_advertised across EVERY candidate, so an accidental
# refresh-all keeps spending until every candidate's been scored.
# Without an explicit cancel button on the global banner, a
# researcher's only option is `taskkill /F /IM python.exe` from
# PowerShell. Not viable for real ops use.
#
# Same shape as the per-candidate cancel:
#   1. Read the recorded PID from the global status file.
#   2. Cross-platform tree-kill (taskkill /T on Win, killpg on POSIX).
#      The kill kills the wrapper AND the refresh subprocess AND any
#      in-flight per-candidate match_advertised subprocess, so the
#      Sonnet calls in flight for that one candidate finish but
#      future ones (next candidate in the loop, future roles in the
#      current one) are saved.
#   3. Mark the global status as "cancelled" so the banner stops.
#
# Tolerant of "already done" — if the run finished before cancel was
# pressed, the PID is gone (we cleared it on mark_global_completed
# via the trigger flow) and the kill silently no-ops. Status still
# gets written to "cancelled" so the UI reaches a clean state.


@_global_router.post("/advertised/refresh-all/cancel")
def cancel_advertised_refresh_all(
    user: str = Depends(current_user),  # noqa: ARG001 — required for auth gate
    db: Session = Depends(get_db),
) -> dict:
    """Cancel an in-flight global advertised refresh-all.

    Safe to call when no run is in flight — the kill is best-effort
    and the global status file always ends up marked "cancelled".

    Cascades to per-candidate match_advertised subprocesses spawned
    by the refresh-all wrapper, plus flips any in-flight per-candidate
    advertised status files to "cancelled". Without that cascade,
    Eoin\'s test on 13 May 2026 hit two failure modes: (1) cost kept
    climbing for a few seconds after Cancel because the per-candidate
    match_advertised the wrapper had just spawned wasn\'t reached by
    taskkill /T cleanly, and (2) the per-candidate status files were
    left in "matching" state, so subsequent per-candidate Re-run
    clicks hit the in-flight guard and 409\'d.
    """
    import time as _time

    from app.db.models import Candidate
    from app.matcher.advertised_run_status import (
        GLOBAL_STATUS_PATH,
        mark_global_cancelled,
    )
    from app.matcher.advertised_run_status import (
        mark_cancelled as mark_adv_cancelled,
    )
    from app.matcher.advertised_run_status import (
        status_path_for as adv_status_path_for,
    )
    from app.matcher.process_kill import (
        kill_matchers_for_candidate,
        kill_process_tree,
    )

    # 1. Kill the global wrapper. Its tree includes the current
    #    refresh_advertised_sources child OR the per-candidate
    #    match_advertised subprocess via Windows /T or POSIX killpg.
    status_payload = _read_status_file(GLOBAL_STATUS_PATH)
    pid = status_payload.get("pid")
    if isinstance(pid, int) and pid > 0:
        kill_process_tree(pid)

    # 2. Belt-and-braces sweep across every candidate. Any
    #    match_advertised subprocess the wrapper had already moved
    #    past (or that the kernel\'s parent-child link didn\'t resolve
    #    cleanly through the `python -c "..." -> subprocess.run(...)`
    #    chain) gets picked up here. kill_matchers_for_candidate
    #    searches by `--candidate <id>` in the python.exe command
    #    line on Windows and pgrep -f on POSIX.
    candidate_ids = [r[0] for r in db.query(Candidate.id).all()]
    swept_per_candidate: dict[str, list[int]] = {}
    for cid in candidate_ids:
        swept = kill_matchers_for_candidate(cid)
        if swept:
            swept_per_candidate[cid] = swept

    # 3. Settle window so any in-flight status writes from dying
    #    subprocesses drain BEFORE we write "cancelled" below. Without
    #    this a dying match_advertised can write "matching" AFTER our
    #    per-candidate mark_cancelled, leaving the status file in-flight
    #    forever and 409-ing future Re-run attempts.
    _POST_KILL_SETTLE_S = 0.25
    if (isinstance(pid, int) and pid > 0) or swept_per_candidate:
        _time.sleep(_POST_KILL_SETTLE_S)

    # 4. Flip every per-candidate advertised status file that\'s
    #    currently in-flight to "cancelled". Releases the in-flight
    #    guard so the next per-candidate Re-run click works without
    #    the researcher having to manually intervene.
    cancelled_per_candidate: list[str] = []
    for cid in candidate_ids:
        per_status = _read_status_file(adv_status_path_for(cid))
        if per_status.get("status") in {"queued", "refreshing", "matching"}:
            mark_adv_cancelled(cid)
            cancelled_per_candidate.append(cid)

    # 5. Mark the global status as cancelled.
    mark_global_cancelled()

    return {
        "status": "cancelled",
        "mode": "refresh-all",
        "pid": pid,
        "per_candidate_swept": swept_per_candidate,
        "per_candidate_cancelled": cancelled_per_candidate,
    }


@_global_router.get("/advertised/global-status")
def get_advertised_global_status(
    user: str = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Return the current global advertised-run status.

    A `null`-shaped response (status field absent) means no run has
    ever happened. A `completed` / `failed` status means the most
    recent run finished with that outcome. Frontend treats those as
    "no progress bar / no banner."

    Same staleness rule as the per-candidate endpoint: an in-flight
    status whose `updated_at` is more than ~8 minutes old gets
    rewritten to "stale" so a stuck wrapper doesn't pin the UI's
    progress bar forever.
    """
    from app.matcher.advertised_run_status import (  # local import keeps the
        read_global_status,  # cli matcher dir off
    )  # the import path
    payload = read_global_status()
    if payload is None:
        # No run has ever happened. Return a deterministic empty
        # shape rather than 404 so the frontend doesn't have to
        # error-handle a "no banner needed" response.
        return {"status": None}

    in_flight_states = {"queued", "refreshing", "matching"}
    if payload.get("status") in in_flight_states:
        try:
            updated_at = datetime.fromisoformat(payload["updated_at"])
            age_seconds = (datetime.now(timezone.utc) - updated_at).total_seconds()
            if age_seconds > _STALE_ADVERTISED_RUN_AFTER_SECONDS:
                payload["status"] = "stale"
                payload["stale_after_seconds"] = int(age_seconds)
        except (KeyError, ValueError):
            pass

    # Per-user workspaces (4 Nov 2026): the refresh scores everyone's
    # candidates, so don't name a candidate this user can't see.
    cid = payload.get("current_candidate")
    if cid and not is_admin(user) and visible_candidate(db, cid, user) is None:
        payload["current_candidate"] = None
        payload["stage_label"] = "Scoring other researchers' candidates"
    return payload
