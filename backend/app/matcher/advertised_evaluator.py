"""
Sonnet semantic ranker for advertised trustee roles.

Sibling of `claude_evaluator.py` — same pattern, same model, same
cost-logging path. The unadvertised evaluator scores
`(candidate, charity-website-text)` pairs; this one scores
`(candidate, advertised-role-posting)` pairs.

Why this exists:
    The advertised pipeline used to score every role with a regex
    keyword pass. That misses anything where the candidate's
    keywords aren't literally present in the role text — the
    canonical example is a candidate with "animals" as a cause
    keyword scoring 0 against the Bumblebee Conservation Trust
    posting because "animals" doesn't literally appear in a role
    description that talks about "bumblebees" and "pollinators".
    Sonnet semantic scoring closes that gap by reading both the
    candidate brief and the role posting and judging fit
    end-to-end. Same shared 0-10 rubric the unadvertised
    evaluator uses, so the researcher sees one consistent scale
    across both lists.

Modes:
    - **mock**: deterministic stub used by tests and offline runs.
      Gives a sensible score from a few simple heuristics so
      pipelines that pass `mode="mock"` still produce ranked
      output without an API key.
    - **live**: real Sonnet call via the Anthropic SDK. Logs
      every call to `outputs/api_cost_log.csv` for audit.

Both modes return the same `AdvertisedEvalResult` shape, so the
caller (`match_advertised.py`) doesn't care which one ran.

Output schema (JSON returned by Claude in live mode):

    {
      "match_score": 0-10 integer (anchored 0-10 rubric, see
                     `MATCH_SCORE_RUBRIC` below),
      "match_rationale": one short paragraph (≤ 3 sentences)
                          explaining the score,
      "facets": {
          "cause_fit": "high" | "medium" | "low",
          "location_fit": "high" | "medium" | "low",
          "governance_fit": "high" | "medium" | "low",
          "role_shape_fit": "high" | "medium" | "low"
      },
      "red_flags": [list of short strings, possibly empty]
    }

`match_score` is clamped server-side regardless of what Claude
returns — the prompt asks for 0-10 with anchors but LLMs drift,
and a 12 surfacing in the UI is the inconsistency we explicitly
closed in commit 8379aed.
"""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import asdict, dataclass, field
from typing import Optional

from anthropic import Anthropic
from app.matcher.brief_format import format_brief_for_claude
from app.matcher.prompt_rules import (
    BESPOKE_RULE,
    GEOGRAPHY_RULE,
    JSON_RETRY_NOTE,
    SKILLS_RULE,
    scoring_model,
)

# Reuse the cost-log + clamp helpers from the unadvertised
# evaluator. Both modules share the same `outputs/api_cost_log.csv`
# audit trail and the same 0-10 clamp. Importing rather than
# duplicating keeps a single source of truth.
from claude_evaluator import _clamp_score, _log_api_call  # type: ignore
from dotenv import load_dotenv

load_dotenv()

# Same Sonnet model as the unadvertised evaluator. Validated against
# Casey's full-Sonnet baseline (`outputs/casey_matches_full_sonnet.csv`).
DEFAULT_LIVE_MODEL = scoring_model()

# Token budget. Advertised prompts are smaller than unadvertised
# (one role posting vs. multi-page scraped charity website), so
# we can be tighter than claude_evaluator's 1024.
DEFAULT_MAX_TOKENS = 1200

# Hard cap on the role description we feed Claude. Most postings
# are 200-2000 words; a 12,000-char ceiling is comfortably above
# even the longest exec-search board write-ups while keeping our
# input-token spend predictable.
MAX_ROLE_DESCRIPTION_CHARS = 12_000

# Hard cap on the candidate brief block. The brief comes in as a
# Python dict serialised to JSON; this cap protects against a
# pathological brief blowing the token budget while leaving plenty
# of room for the full Robin / Casey-style structured blocks.
MAX_BRIEF_CHARS = 8_000

# Per-call timeout for a single Sonnet evaluation. A typical call is
# 1-3s; setting 90s gives 30x headroom for slow network / heavy model
# load, but bounds the worst case so a single hung response can't
# eat the subprocess's 30-minute budget. The Anthropic SDK defaults
# to no timeout, which is exactly the failure mode that timed out
# Eoin's first big-pool live run.
PER_CALL_TIMEOUT_SECONDS = 90


# Anchored 0-10 rubric. Mirrors the one in claude_evaluator.py
# (task #178/#180 mirror) so a 7 means the same thing on advertised
# and unadvertised lists, and the cause-alignment cap applies the
# same way on both sides.
MATCH_SCORE_RUBRIC = """match_score is 0-10 for how well the role fits the candidate's \
skills, interests, and geography. Use this rubric — the cause-alignment cap \
above applies on top of the rubric (a misaligned-cause role cannot exceed 5/10 \
no matter what):
    0-2 = no reasonable connection; surface only if list is short
    3-4 = misaligned cause + weak skill fit
    5-6 = misaligned or weak cause (HARD CAP regardless of other strengths)
    7-8 = strong cause + the skills the charity asks for + workable geography, with at most one of these merely adequate
    9-10= EVERYTHING lines up: cause, the specific skills asked for, live vacancy, geography/attendance and any strict criteria
Do NOT exceed 10. If you find yourself wanting to score higher, use 10 \
and explain in match_rationale."""


@dataclass
class AdvertisedEvalResult:
    """Structured outcome of one (candidate, advertised-role) evaluation.

    `role_url` is the stable identity field — same value as the
    `match_key` we use on the Match table for advertised rows.
    """

    role_url: str
    match_score: Optional[int] = None
    match_rationale: Optional[str] = None
    facets: dict = field(default_factory=dict)
    red_flags: list[str] = field(default_factory=list)
    mode: str = "mock"

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2)


# -----------------------------------------------------------
# Prompt construction
# -----------------------------------------------------------

def _truncate(text: str, limit: int) -> str:
    """Truncate `text` to `limit` characters with a visible marker.

    Marker rather than silent cut so prompt-debug eyeballs can see
    where the text was cropped.
    """
    if not text or len(text) <= limit:
        return text or ""
    return (
        text[:limit]
        + f"\n\n[... truncated, {len(text) - limit:,} more chars omitted]"
    )


def build_system_block(candidate_brief: dict) -> str:
    """Build the static portion of the evaluation prompt — everything
    that\'s the same across every role in a given candidate\'s scoring
    run. Sent to Anthropic in the `system` parameter so it can be
    prompt-cached (task #120).

    Contains: instructions, scoring rubric, candidate brief, facet
    definitions, JSON output schema. None of these change between
    role evaluations within a single run, so caching the whole block
    earns a ~10x discount on the cached portion across the remaining
    359 roles of a typical advertised re-score.
    """
    brief_text = _truncate(
        format_brief_for_claude(candidate_brief), MAX_BRIEF_CHARS,
    )
    return f"""You are matching a candidate to an advertised UK trustee role for the \
Step on Board programme. Read the candidate brief and the role posting, \
then return one JSON object scoring the fit.

Important:
- CRITICAL — Cause alignment is the PRIMARY scoring factor (task #178): The candidate's primary cause/interest is the dominant gate on the final score. Use this rough weighting:
    Cause/interest alignment:    ~60% of score
    Skills + governance fit:     ~25% of score
    Geography/availability:      ~15% of score
If the candidate's stated primary cause/interest does NOT align with the charity's primary focus area, the score MUST CAP at 5/10 regardless of skill or geographic fit. A lawyer who wants an ENVIRONMENT charity should NOT score above 5 for a lawyer-friendly MENTAL HEALTH charity — the skill match is real but the cause is misaligned, and a misaligned cause is a no-send.
Examples of misalignment that MUST cap at 5/10:
    - Candidate wants performing arts, charity is mental health → max 5
    - Candidate wants environment/outdoor, charity is online safety → max 5
    - Candidate wants children's education, charity is animal welfare → max 5
Examples of alignment (no cap from this rule):
    - Candidate wants children's education, charity is a school MAT → cause-aligned
    - Candidate wants performing arts, charity is a theatre → cause-aligned
    - Candidate wants cyber/online safety, charity focuses on digital harm → cause-aligned
A candidate's secondary interests CAN justify higher scores if the charity matches those — but the researcher's PRIMARY cause statement is the dominant gate.
{SKILLS_RULE}{GEOGRAPHY_RULE}{BESPOKE_RULE}- Be honest. The researcher relies on these scores to decide where to spend \
their day. A wrong "8" wastes hours of follow-up; a missed "8" costs a \
candidate a great match.
- Reason from the FULL brief — including narrative sections like "Motivation" \
and "Working style" — not just the keyword/cause fields. Two candidates with \
identical causes can be very different fits for the same role.
- The candidate's `avoid_role_titles` list is a HARD exclusion. If the role \
title contains any of those terms (case-insensitive substring match), \
return match_score = 0 and explain in match_rationale.
- If the role's geography is reachable but not ideal, that's a "moderate fit" \
factor, not a deal-breaker — flag it in facets.location_fit but score on \
overall fit.

{MATCH_SCORE_RUBRIC}

Facet scoring (each "high" / "medium" / "low"):
- cause_fit       — how well the role's mission aligns with the candidate's causes and interests
- location_fit    — geography practicality (can they realistically attend board meetings?)
- governance_fit  — does their professional / governance background match what the role asks for?
- role_shape_fit  — chair vs trustee, finance committee vs general, time commitment alignment

red_flags is a list of short strings flagging things the researcher should know — \
e.g. "Closes in 4 days", "Treasurer-style hands-on bookkeeping risk", "Charity in \
crisis (recent CEO departure mentioned in description)". Empty list if no concerns.

CANDIDATE BRIEF:
{brief_text}

Return your answer as a single JSON object with these fields:
{{
  "match_score": int (0-10),
  "match_rationale": str (one short paragraph, max 3 sentences),
  "facets": {{
    "cause_fit": "high" | "medium" | "low",
    "location_fit": "high" | "medium" | "low",
    "governance_fit": "high" | "medium" | "low",
    "role_shape_fit": "high" | "medium" | "low"
  }},
  "red_flags": [list of short strings, possibly empty]
}}
Return ONLY the JSON object, no surrounding prose or markdown."""


def build_user_message(role: dict) -> str:
    """Build the per-role user message — the only part of the prompt
    that varies across calls within a single candidate's run. Kept
    short so the non-cached tokens per call stay minimal.
    """
    description = _truncate(role.get("description") or "", MAX_ROLE_DESCRIPTION_CHARS)
    return f"""ROLE POSTING:
Title:         {role.get("role_title") or ""}
Charity:       {role.get("charity_name") or ""}
Location:      {role.get("location") or ""}
Closing date:  {role.get("closing_date") or ""}
Time commit.:  {role.get("time_commitment") or ""}
Source:        {role.get("source") or ""}
URL:           {role.get("role_url") or ""}

Description:
{description}"""


def build_prompt(candidate_brief: dict, role: dict) -> str:
    """Backwards-compat wrapper combining system + user blocks into a
    single string. The live evaluator now uses the split form so the
    static portion can be prompt-cached, but tests and ad-hoc
    debugging still consume the concatenated string.
    """
    return build_system_block(candidate_brief) + "\n\n" + build_user_message(role)


# -----------------------------------------------------------
# Mock evaluator (heuristic stub — used for tests + offline runs)
# -----------------------------------------------------------

def _mock_evaluate(candidate_brief: dict, role: dict) -> AdvertisedEvalResult:
    """Deterministic stand-in for a Claude call.

    Reproduces the headline behaviour Claude would deliver — score
    in 0-10, structured rationale — without making a network call.
    Tests pin against this shape; offline runs in dev environments
    that don't have an API key still produce a ranked output.

    Heuristic logic:
        - +5 if any candidate cause/interest term literally appears
          in the role's title/charity/description haystack.
        - +3 if any candidate skill term appears.
        - +2 if location text matches one of the candidate's
          geography terms (region/town).
        - 0 if the role title contains any avoid-list term
          (the prompt's hard-exclusion rule baked in here too).
        - Clamped to 0-10 via the shared `_clamp_score`.

    Mock score is informative-shaped, not researcher-grade. Live
    Claude is what we trust.
    """
    role_title = (role.get("role_title") or "").lower()
    haystack_parts = [
        role.get("role_title") or "",
        role.get("charity_name") or "",
        role.get("description") or "",
    ]
    haystack = " ".join(haystack_parts).lower()
    location = (role.get("location") or "").lower()

    # Hard exclusion via avoid_role_titles — same rule the live
    # prompt enforces.
    avoid = [t.lower() for t in (candidate_brief.get("avoid_role_titles") or [])]
    if any(term and term in role_title for term in avoid):
        return AdvertisedEvalResult(
            role_url=role.get("role_url") or "",
            match_score=0,
            match_rationale=(
                f"Role title contains an avoid-list term — "
                f"{', '.join(t for t in avoid if t in role_title)}. "
                f"Hard-excluded per candidate brief."
            ),
            facets={
                "cause_fit": "low",
                "location_fit": "low",
                "governance_fit": "low",
                "role_shape_fit": "low",
            },
            red_flags=["Role title hits candidate's avoid list (mock)"],
            mode="mock",
        )

    score = 0

    # Cause / interest signal — flatten any natural-language
    # interest fields into a list of words to match.
    interest_terms = _interest_terms(candidate_brief)
    if any(term and term in haystack for term in interest_terms):
        score += 5
        cause_fit = "high"
    else:
        cause_fit = "low"

    # Skill signal.
    skills = [s.lower() for s in (candidate_brief.get("skills") or [])]
    if any(s and s in haystack for s in skills):
        score += 3
        governance_fit = "high"
    else:
        governance_fit = "low"

    # Location signal.
    geo_terms = _geography_terms(candidate_brief)
    if any(g and g in location for g in geo_terms):
        score += 2
        location_fit = "high"
    elif location.strip():
        location_fit = "medium"
    else:
        location_fit = "low"

    return AdvertisedEvalResult(
        role_url=role.get("role_url") or "",
        match_score=_clamp_score(score),
        match_rationale=(
            "Mock evaluator: heuristic match against cause + skill + "
            "geography terms in the brief. Replace with live Sonnet for "
            "researcher-grade scoring."
        ),
        facets={
            "cause_fit": cause_fit,
            "location_fit": location_fit,
            "governance_fit": governance_fit,
            "role_shape_fit": "medium",  # mock can't judge shape — neutral middle
        },
        red_flags=[],
        mode="mock",
    )


def _interest_terms(brief: dict) -> list[str]:
    """Pull a flat list of interest/cause terms from the candidate
    brief, lowercased. Best-effort — handles the structured
    `interests.primary_cause` / `interests.sub_areas` shape from
    `main.py` plus simpler "causes" / "interests" list fields."""
    out: list[str] = []
    interests = brief.get("interests")
    if isinstance(interests, dict):
        primary = interests.get("primary_cause")
        if isinstance(primary, str):
            out.append(primary.lower())
        for s in interests.get("sub_areas", []) or []:
            if isinstance(s, str):
                out.append(s.lower())
    elif isinstance(interests, list):
        out.extend(s.lower() for s in interests if isinstance(s, str))
    for s in brief.get("causes", []) or []:
        if isinstance(s, str):
            out.append(s.lower())
    return out


def _geography_terms(brief: dict) -> list[str]:
    """Pull lowercase geography terms from the brief. Same
    best-effort approach as `_interest_terms` — handles the
    structured `home_location.region` + `geography.willing_to_travel_to`
    shape from `main.py` plus simpler list fields."""
    out: list[str] = []
    home = brief.get("home_location")
    if isinstance(home, dict):
        for v in home.values():
            if isinstance(v, str):
                out.append(v.lower())
    geo = brief.get("geography")
    if isinstance(geo, dict):
        primary = geo.get("primary")
        if isinstance(primary, str):
            out.append(primary.lower())
        for c in geo.get("willing_to_travel_to", []) or []:
            if isinstance(c, str):
                out.append(c.lower())
    return out


# -----------------------------------------------------------
# Live evaluator (real Sonnet call)
# -----------------------------------------------------------

# Used to pull a JSON object out of Claude's response if it
# wrapped the answer in markdown fences or added preamble despite
# the "ONLY JSON" instruction.
_JSON_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)


def _parse_claude_json(text: str) -> dict:
    """Lift a JSON object from Claude's response.

    Handles three cases (in order of preference):
    1. The whole response IS the JSON object (the happy path).
    2. The response is wrapped in ```json ... ``` markdown fences.
    3. The response has prose around a JSON object — fall back
       to the first {...} block.

    Raises RuntimeError with a snippet of the response if no JSON
    can be parsed at all, so callers can surface a useful error
    instead of a bare JSONDecodeError.
    """
    cleaned = text.strip()

    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*\n?", "", cleaned)
        cleaned = re.sub(r"\n?```\s*$", "", cleaned)
        cleaned = cleaned.strip()

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError as outer_err:
        match = _JSON_OBJECT_RE.search(cleaned)
        if not match:
            raise RuntimeError(
                f"Claude response did not contain a JSON object. "
                f"First 300 chars: {text[:300]!r}"
            ) from outer_err
        try:
            return json.loads(match.group(0))
        except json.JSONDecodeError as inner_err:
            raise RuntimeError(
                f"Found {{...}} block but it was not valid JSON: {inner_err}. "
                f"First 300 chars: {text[:300]!r}"
            ) from inner_err


def _get_api_key() -> str:
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        raise RuntimeError(
            "ANTHROPIC_API_KEY is not set. Add it to .env in the project "
            "root or export it in your shell before running with mode='live'."
        )
    return key


def _live_evaluate(
    candidate_brief: dict,
    role: dict,
    *,
    model: str = DEFAULT_LIVE_MODEL,
) -> AdvertisedEvalResult:
    """Real Sonnet call. Sends the prompt with the static portion
    (instructions + rubric + brief + JSON schema) in the `system`
    parameter, marked for prompt caching (task #120). Per-role
    content (ROLE POSTING) goes in a user message so it doesn't
    invalidate the cache.

    Cache hit lifecycle within a single candidate's run:
        Role 1     → cache write (system block costs +25% surcharge)
        Roles 2-N  → cache read on system block at 10% of input price

    For a 360-role advertised run that\'s ~50% input-token cost
    reduction overall.
    """
    client = Anthropic(api_key=_get_api_key())
    system_block = build_system_block(candidate_brief)
    user_message = build_user_message(role)

    # One retry if the reply isn't valid JSON (3 Nov 2026: a stray
    # double quote inside the rationale crashed a bench run).
    for attempt in range(2):
        response = client.messages.create(
            model=model,
            max_tokens=DEFAULT_MAX_TOKENS,
            system=[
                {
                    "type": "text",
                    "text": system_block,
                    "cache_control": {"type": "ephemeral"},
                },
            ],
            messages=[{"role": "user", "content": user_message + (JSON_RETRY_NOTE if attempt else "")}],
            timeout=PER_CALL_TIMEOUT_SECONDS,
        )

        # Log to the audit CSV BEFORE parsing — record the cost even if
        # Claude's output is unparseable. Identity uses the role URL +
        # charity name so the cost log row is greppable.
        audit_identity = (
            role.get("role_url")
            or f"{role.get('charity_name') or 'unknown'}: {role.get('role_title') or ''}"
        )
        # cache_creation_input_tokens / cache_read_input_tokens are only
        # present on the usage object when prompt caching is in use.
        # Default to 0 if absent so the cost log keeps a stable shape.
        cache_create = getattr(response.usage, "cache_creation_input_tokens", 0) or 0
        cache_read = getattr(response.usage, "cache_read_input_tokens", 0) or 0
        _log_api_call(
            operation="advertised_evaluate",
            charity_name=audit_identity,
            model=model,
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
            cache_creation_input_tokens=cache_create,
            cache_read_input_tokens=cache_read,
        )

        text = "".join(
            block.text for block in response.content if hasattr(block, "text")
        )
        try:
            data = _parse_claude_json(text)
            break
        except RuntimeError:
            if attempt:
                raise

    facets = data.get("facets") or {}
    if not isinstance(facets, dict):
        facets = {}

    red_flags = data.get("red_flags") or []
    if not isinstance(red_flags, list):
        red_flags = []
    red_flags = [str(f) for f in red_flags if f]

    return AdvertisedEvalResult(
        role_url=role.get("role_url") or "",
        match_score=_clamp_score(data.get("match_score")),
        match_rationale=data.get("match_rationale"),
        facets=facets,
        red_flags=red_flags,
        mode="live",
    )


# -----------------------------------------------------------
# Public entry point
# -----------------------------------------------------------

def evaluate_role(
    candidate_brief: dict,
    role: dict,
    *,
    mode: str = "mock",
    model: str = DEFAULT_LIVE_MODEL,
) -> AdvertisedEvalResult:
    """Score one advertised role against one candidate.

    `mode` is "mock" (default — free, no network) or "live"
    (real Sonnet call, billed to whichever workspace's key is in
    the environment).

    The result's `match_score` is always in 0-10 (None if the
    evaluator couldn't produce a number, e.g. a malformed live
    response). Callers can sort on it directly.
    """
    if mode == "mock":
        return _mock_evaluate(candidate_brief, role)
    if mode == "live":
        return _live_evaluate(candidate_brief, role, model=model)
    raise ValueError(f"unknown mode: {mode!r} (expected 'mock' or 'live')")


# -----------------------------------------------------------
# CLI for solo testing
# -----------------------------------------------------------

def _load_robin() -> dict:
    """Load Robin's candidate dict from main.py without making
    matcher/ a package. Mirrors the helper in claude_evaluator.py."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from main import ROBIN  # type: ignore
    return ROBIN


def main() -> None:
    """Smoke-test entry point. Evaluates one canned role against
    Robin's brief in mock mode (default) or live mode (--live).

    Use --live to confirm the prompt renders, the API key works,
    and the JSON parser handles a real response. Each --live call
    spends roughly one cent.
    """
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    flags = {a for a in sys.argv[1:] if a.startswith("--")}
    mode = "live" if "--live" in flags else "mock"

    role = {
        "role_title": args[0] if len(args) > 0 else "Trustee with Performing-Arts Background",
        "charity_name": args[1] if len(args) > 1 else "London Youth Theatre",
        "location": "Hybrid: London",
        "closing_date": "30 June 2026",
        "time_commitment": "4 hours / month",
        "description": (
            "We are a small London-based youth theatre charity supporting "
            "young people aged 14-25 to develop performance skills and "
            "consider careers in the performing arts. We're looking for a "
            "trustee with finance and governance experience to join our "
            "board, ideally with personal connection to performing arts."
        ),
        "role_url": "https://example.org/youth-theatre-trustee",
        "source": "smoke-test",
    }

    candidate = _load_robin()
    print(f"Candidate: {candidate['name']}")
    print(f"Role:      {role['role_title']} @ {role['charity_name']}")
    print(f"Mode:      {mode}{' (real Sonnet, billed)' if mode == 'live' else ' (free)'}")
    print()

    result = evaluate_role(candidate, role, mode=mode)
    print("=== Result ===")
    print(result.to_json())


if __name__ == "__main__":
    main()
