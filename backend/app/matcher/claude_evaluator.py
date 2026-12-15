"""
Evaluates a scanned charity's pages for evidence of an open trustee
role and a match to a candidate's profile.

The evaluator runs in one of two modes:

- **mock mode**: a deterministic heuristic that scans the page text for
  recruitment-language keywords and returns a structured result. Costs
  nothing, requires no network, and is what the unit tests pin against.
- **live mode**: forwards the same prompt to Claude via the Anthropic
  API and parses the JSON response. Requires `ANTHROPIC_API_KEY` in
  `.env` (loaded automatically at import time).

Both modes return the same `EvalResult` shape, so the orchestrator
(`src/match_charities.py`) does not care which one ran.

Every live API call is logged to `outputs/api_cost_log.csv` with
timestamp, charity name, model, token counts, and cost in USD. This
gives TU a permanent audit trail without needing access to the
Anthropic Console.

Run as a script:

    # Mock-mode evaluation against one charity (default — free, no API)
    python src\\claude_evaluator.py www.example.org "Example Charity"

    # Live-mode evaluation (real Claude call, billed to TU)
    python src\\claude_evaluator.py www.example.org --live

    # Tiny API-connectivity smoke test (~$0.0001)
    python src\\claude_evaluator.py --ping

    # Show running totals from the cost log
    python src\\claude_evaluator.py --cost-summary
"""

import csv
import json
import os
import re
import sys
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

from anthropic import Anthropic
from app.matcher.brief_format import format_brief_for_claude
from app.matcher.prompt_rules import (
    BESPOKE_RULE,
    GEOGRAPHY_RULE,
    JSON_RETRY_NOTE,
    SKILLS_RULE,
    fast_model,
    scoring_model,
)
from dotenv import load_dotenv
from website_scanner import CharityScanResult, scan_charity

# Load .env once at import. python-dotenv silently no-ops if the file
# doesn't exist, which is what we want for mock-mode runs and tests.
load_dotenv()

# Default model. Sonnet 4.6 is ~5x cheaper than Opus and plenty smart
# for "read this charity homepage and tell me if there's a trustee
# vacancy" — which is a careful-reading job, not a frontier-intelligence
# job. Easy to override per-call when we need to.
DEFAULT_LIVE_MODEL = scoring_model()

# Cheap-triage model. Used as Stage 2 of the cascade to ask a simple
# "is there a vacancy on this site, yes/no + quote" question. ~1/15
# the cost of Sonnet for a job Haiku is genuinely good at — bounded
# comprehension, not nuanced judgment.
TRIAGE_MODEL = fast_model()

# Cap the response size — the JSON object we ask for is short, no need
# to leave room for prose. Keeps token spend predictable.
DEFAULT_MAX_TOKENS = 1024
TRIAGE_MAX_TOKENS = 400  # smaller — triage output is yes/no + a short quote

# -----------------------------------------------------------
# API cost logging
# -----------------------------------------------------------
# Every live API call writes one row to outputs/api_cost_log.csv. This
# gives TU a permanent audit trail — "what did we spend, on what, and
# when" — without needing access to the Anthropic Console.
#
# Stored in outputs/ which is gitignored (operational data, has
# timestamps; we hand TU the CSV directly when they want it).

API_COST_LOG = Path("outputs/api_cost_log.csv")

API_COST_LOG_FIELDS = [
    "timestamp",
    "operation",
    "charity_name",
    "model",
    "input_tokens",
    "output_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
    "cost_usd",
    # Which candidate the call was for (4 Nov 2026), so the cost chip
    # can show each researcher their own spend. Set by the matcher
    # entrypoints via TM_COST_CANDIDATE; blank for bench runs etc.
    "candidate_id",
]
COST_CANDIDATE_ENV = "TM_COST_CANDIDATE"

# Anthropic list prices in USD per million tokens (input rate, output rate).
# Sourced from the Anthropic pricing page; update if Anthropic changes
# pricing or we add new models. Values left at 0 for unknown models so
# logging never fails — cost can be backfilled from the token counts.
MODEL_PRICING_USD_PER_MTOK = {
    # (input, output) list prices per MTok. Cache rates are in
    # MODEL_CACHE_USD_PER_MTOK below because they differ by model.
    # Checked against platform.claude.com/docs/en/about-claude/pricing
    # on 3 Nov 2026.
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-opus-5-5": (4.0, 20.0),
    "claude-haiku-5-5": (0.10, 0.50),  # prompts up to 100K tokens
    "claude-sonnet-4-6": (3.0, 15.0),
    "claude-opus-4-7": (15.0, 75.0),
    "claude-opus-4-6": (15.0, 75.0),
    "claude-haiku-4-5": (1.0, 5.0),
    "claude-haiku-4-5-20251001": (1.0, 5.0),
}

# (5-minute cache write, cache read) per MTok, where they differ from
# the input-rate multipliers below. The 5.5 models' cache reads are
# 0.05x input (Sonnet, Opus) rather than the older 0.10x.
MODEL_CACHE_USD_PER_MTOK = {
    "claude-sonnet-5-5": (2.50, 0.10),
    "claude-opus-5-5": (5.00, 0.20),
    "claude-haiku-5-5": (0.125, 0.01),
}


# Anthropic prompt-caching multipliers (applied to the input rate).
# Source: https://docs.anthropic.com/en/docs/build-with-claude/prompt-caching
#   - Cache writes: 1.25× input rate (one-time surcharge per cache write)
#   - Cache reads:  0.10× input rate (the discount that pays for caching)
# Output tokens are unchanged either way.
CACHE_WRITE_MULT = 1.25
CACHE_READ_MULT = 0.10


def _calculate_cost_usd(
    model: str,
    input_tokens: int,
    output_tokens: int,
    cache_creation_input_tokens: int = 0,
    cache_read_input_tokens: int = 0,
) -> float:
    """Compute USD cost for one API call from list prices.

    Returns 0.0 if the model isn't in our price table so a missing-price
    entry never crashes an evaluation. The token counts are still
    logged so the cost can be backfilled later.

    Prompt-caching breakdown (Anthropic's billing model, see #120):
      - input_tokens                = fresh uncached input → in_rate
      - cache_creation_input_tokens = first write to cache → in_rate × 1.25
      - cache_read_input_tokens     = subsequent reads     → in_rate × 0.10
      - output_tokens                                       → out_rate

    Default values keep the function backwards-compatible with any
    callsite that hasn't been migrated to pass cache tokens yet.
    """
    pricing = MODEL_PRICING_USD_PER_MTOK.get(model)
    if pricing is None:
        return 0.0
    in_rate, out_rate = pricing
    write_rate, read_rate = MODEL_CACHE_USD_PER_MTOK.get(
        model, (in_rate * CACHE_WRITE_MULT, in_rate * CACHE_READ_MULT)
    )
    fresh_cost = input_tokens * in_rate
    cache_write_cost = cache_creation_input_tokens * write_rate
    cache_read_cost = cache_read_input_tokens * read_rate
    output_cost = output_tokens * out_rate
    return (
        fresh_cost + cache_write_cost + cache_read_cost + output_cost
    ) / 1_000_000


def _log_api_call(
    *,
    operation: str,
    charity_name: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
    cache_creation_input_tokens: int = 0,
    cache_read_input_tokens: int = 0,
) -> float:
    """Append one row to the API cost log CSV. Returns the USD cost.

    Writes are best-effort: if the file is locked or the directory is
    read-only, we print a warning to stderr but never raise. A logging
    failure must not lose a successful API call.

    cache_creation_input_tokens / cache_read_input_tokens default to 0
    for legacy callers that don\'t use prompt caching. The Anthropic
    response only populates these when caching is in use.
    """
    cost_usd = _calculate_cost_usd(
        model,
        input_tokens,
        output_tokens,
        cache_creation_input_tokens=cache_creation_input_tokens,
        cache_read_input_tokens=cache_read_input_tokens,
    )
    timestamp = datetime.now().isoformat(timespec="seconds")

    try:
        API_COST_LOG.parent.mkdir(parents=True, exist_ok=True)
        # Migrate pre-#120 CSV files that have the OLD 7-column header
        # to the new 9-column shape. The wrong way (appending 9-value
        # rows under a 7-column header) shifts cost_usd into a non-cost
        # column and breaks the cost-tracker summary, which is exactly
        # the bug that prompted this fix on 19 May 2026.
        is_new_file = not API_COST_LOG.exists()
        if not is_new_file:
            try:
                with API_COST_LOG.open("r", encoding="utf-8") as fh_check:
                    header = fh_check.readline().strip()
                expected_header = ",".join(API_COST_LOG_FIELDS)
                if header == ",".join(API_COST_LOG_FIELDS[:-1]):
                    # 9-column log from before candidate_id: add the
                    # column in place (blank for old rows) rather than
                    # rotating, so all-time totals survive.
                    with API_COST_LOG.open("r", encoding="utf-8", newline="") as fh_old:
                        old_rows = list(csv.DictReader(fh_old))
                    with API_COST_LOG.open("w", encoding="utf-8", newline="") as fh_new:
                        w = csv.DictWriter(fh_new, fieldnames=API_COST_LOG_FIELDS)
                        w.writeheader()
                        for row in old_rows:
                            row.setdefault("candidate_id", "")
                            w.writerow({k: row.get(k, "") for k in API_COST_LOG_FIELDS})
                    header = expected_header
                if header and header != expected_header:
                    # Rotate old log out of the way; new writes start fresh
                    # with the correct header. Anthropic Console has the
                    # authoritative billing record so this isn't a data
                    # loss — it's a schema rotation for the local cost
                    # chip.
                    rotated = API_COST_LOG.with_name(
                        f"api_cost_log_pre_caching_{timestamp.replace(':', '-')}.csv"
                    )
                    API_COST_LOG.rename(rotated)
                    is_new_file = True
            except OSError:
                # If we can't read the existing file (perms, etc.),
                # fall through and append. Worst case the chip stays
                # broken until next deploy.
                pass

        with API_COST_LOG.open("a", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=API_COST_LOG_FIELDS)
            if is_new_file:
                writer.writeheader()
            writer.writerow({
                "timestamp": timestamp,
                "operation": operation,
                "charity_name": charity_name,
                "model": model,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cache_creation_input_tokens": cache_creation_input_tokens,
                "cache_read_input_tokens": cache_read_input_tokens,
                "cost_usd": f"{cost_usd:.6f}",
                "candidate_id": os.environ.get(COST_CANDIDATE_ENV, ""),
            })
    except OSError as exc:
        print(f"[warn] failed to write API cost log: {exc}", file=sys.stderr)

    return cost_usd

# Hard cap on how much text we feed into a single evaluation prompt.
# 40,000 chars is roughly 10,000 tokens, which is plenty for the
# homepage + 5 subpages we currently scan and well within Claude's
# context window even leaving room for the system prompt and response.
MAX_PROMPT_CONTENT_CHARS = 40_000


@dataclass
class EvalResult:
    """Structured outcome of a single charity-vs-candidate evaluation."""

    charity_name: str
    has_evidence: bool                       # True if the pages show a real vacancy
    evidence_quote: Optional[str] = None     # exact quote from the page (if any)
    evidence_url: Optional[str] = None       # the page URL the quote came from
    closing_date: Optional[str] = None       # ISO date string if mentioned
    role_summary: Optional[str] = None       # short description of the role
    match_score: Optional[int] = None        # 1-10 fit for the candidate
    match_rationale: Optional[str] = None    # one-line why-it-fits
    reason_no_evidence: Optional[str] = None # used when has_evidence is False
    # Strength of vacancy evidence found on the charity's site (task #169):
    #   "live"    - specific current vacancy ad / posting / campaign
    #   "implied" - general invitation to apply (governance text, AGM
    #               election language) but no specific current opening
    #   "none"    - no trustee/vacancy info at all
    # Defaults to None for backwards-compat with rows produced before
    # the field was introduced (older cache hits, older payload_json).
    vacancy_evidence: Optional[str] = None
    mode: str = "mock"                       # "mock" or "live"

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2)


# -----------------------------------------------------------
# Prompt construction (used by both mock and live modes)
# -----------------------------------------------------------

def build_system_block_unadv(candidate: dict) -> str:
    """Static portion of the unadvertised-evaluator prompt — sent to
    Anthropic as a cacheable `system` block (task #120).

    Contains: instructions, evaluation rules, scoring rubric,
    candidate profile, JSON output schema. None of these change
    between charity evaluations within a single candidate\'s run.

    The variable portion (charity name + scanned web pages) goes in
    the user message and is NOT cached, since it changes every call.
    """
    candidate_block = format_brief_for_claude(candidate)

    return f"""You are helping match a candidate to UK trustee opportunities for the Step \
on Board programme. You will be shown text scraped from one charity\'s website. \
Your job is to determine whether the pages contain real evidence of an open \
trustee vacancy that genuinely fits the candidate.

Important rules:
- CRITICAL — Cause alignment is the PRIMARY scoring factor (task #178): The candidate\'s primary cause/interest is the dominant gate on the final score. Use this rough weighting:
    Cause/interest alignment:    ~60% of score
    Skills + governance fit:     ~25% of score
    Geography/availability:      ~15% of score
If the candidate\'s stated primary cause/interest does NOT align with the charity\'s primary focus area, the score MUST CAP at 5/10 regardless of skill or geographic fit. A lawyer who wants an ENVIRONMENT charity should NOT score above 5 for a lawyer-friendly MENTAL HEALTH charity — the skill match is real but the cause is misaligned, and a misaligned cause is a no-send.
Examples of misalignment that MUST cap at 5/10:
    - Candidate wants performing arts, charity is mental health → max 5
    - Candidate wants environment/outdoor, charity is online safety → max 5
    - Candidate wants children\'s education, charity is animal welfare → max 5
Examples of alignment (no cap from this rule):
    - Candidate wants children\'s education, charity is a school MAT → cause-aligned
    - Candidate wants performing arts, charity is a theatre → cause-aligned
    - Candidate wants cyber/online safety, charity focuses on digital harm → cause-aligned
A candidate\'s secondary interests CAN justify higher scores if the charity matches those — but the researcher\'s PRIMARY cause statement is the dominant gate.
{SKILLS_RULE}{GEOGRAPHY_RULE}{BESPOKE_RULE}- Only return has_evidence: true if there is a CONCRETE statement of a current \
trustee opening — for example a recruitment page, a "we are looking for trustees" \
statement, an explicit vacancy ad, or a clearly dated board-recruitment notice.
- Do NOT speculate. If the pages talk about the charity\'s mission, donate or \
volunteer in non-trustee ways, or just list current trustees, that is NOT \
evidence of an opening.
- If a closing date is mentioned, capture it as a string. Prefer ISO \
(YYYY-MM-DD) when the year is explicit. If only a day-and-month is given \
(e.g. "Sunday 10 May", "31st May"), return that string verbatim — our \
post-processor can resolve the year. If only a relative phrase is given \
(e.g. "applications open until further notice", "ongoing"), return null.
- match_score is 0-10 for how well the role fits the candidate\'s skills, \
interests, and geography. Use this rubric — it is shared with the \
advertised matcher so the researcher sees one consistent scale across \
both lists. The cause-alignment cap above applies on top of the \
rubric (a misaligned-cause role cannot exceed 5/10 no matter what):
    0-2 = no reasonable connection; surface only if list is short
    3-4 = misaligned cause + weak skill fit
    5-6 = misaligned or weak cause (HARD CAP regardless of other strengths)
    7-8 = strong cause + the skills the charity asks for + workable geography, with at most one of these merely adequate
    9-10= EVERYTHING lines up: cause, the specific skills asked for, live vacancy, geography/attendance and any strict criteria
Do NOT exceed 10. If you find yourself wanting to score higher than 10, \
use 10 and explain why in match_rationale.
- CRITICAL — vacancy-evidence cap (task #169): A score above 6/10 \
requires CLEAR EVIDENCE of a live or imminent trustee vacancy — a \
current ad, a posting dated within the last 3 months, "we are seeking \
trustees in [year]", or a specific named board-recruitment campaign. \
If you ONLY find standard governance text ("trustees are elected at \
our AGM", "interested candidates should check our vacancies page", \
general invitations to apply someday) WITHOUT a specific current \
opening, the score MUST cap at 6/10 regardless of how strong the \
cause/location/skill fit is. The point of this matcher is to surface \
ACTIONABLE opportunities, not aspirational ones. A perfect \
cause+location+skill match for a charity with no current opening is \
at best a 6 — it tells the researcher "monitor this one", not "send \
the candidate".
- CRITICAL — saturated board (task #169): If the charity\'s current \
board ALREADY contains a trustee with the candidate\'s primary skill \
or background (e.g. another lawyer when candidate is a lawyer, \
another accountant when candidate is an accountant, another marketing \
director when candidate is in marketing), this is NOT a positive \
signal. Boards generally need skills they are MISSING, not duplicates \
of what they already have. Treat this as a small NEGATIVE (subtract \
1-2 points) UNLESS the charity has explicitly said they want more \
of that profile (e.g. "we want to expand our legal sub-committee"). \
Do NOT frame it as "this validates the candidate fits" — that \
reasoning is backwards.
- Also return a `vacancy_evidence` field with the value `"live"`, \
`"implied"`, or `"none"` matching the strength of vacancy evidence \
you found:
    "live"    = a specific current vacancy ad, posting, recruitment \
campaign, or dated call for trustee applications
    "implied" = a governance page that invites applications generally \
(AGM elections, "check our vacancies page", standing invitation) but \
NO specific current opening
    "none"    = no vacancy or trustee-recruitment language found at all
- evidence_quote should be a verbatim short quote from the page (one or two \
sentences max).
- evidence_url should be the exact page URL (look for the "=== PAGE: ..." \
markers in the user message).

Candidate profile:
{candidate_block}

Return your answer as a single JSON object with these fields:
{{
  "has_evidence": bool,
  "evidence_quote": str or null,
  "evidence_url": str or null,
  "closing_date": str or null,
  "role_summary": str or null,
  "match_score": int (0-10),
  "match_rationale": str or null,
  "reason_no_evidence": str or null,
  "vacancy_evidence": "live" | "implied" | "none"
}}
Return ONLY the JSON object, no surrounding prose or markdown."""


def build_user_message_unadv(charity_name: str, scanned_text: str) -> str:
    """Per-charity user message — varies every call, NOT cached."""
    if len(scanned_text) > MAX_PROMPT_CONTENT_CHARS:
        scanned_text = (
            scanned_text[:MAX_PROMPT_CONTENT_CHARS]
            + f"\n\n[... truncated, {len(scanned_text) - MAX_PROMPT_CONTENT_CHARS:,} more chars omitted]"
        )
    return f"""Charity name: {charity_name}

Charity website pages scanned (each delimited by "=== PAGE: <url> ==="):
{scanned_text}"""


def build_prompt(candidate: dict, charity_name: str, scanned_text: str) -> str:
    """Build the prompt sent to Claude for one charity evaluation.

    Kept as a single string so it's easy to inspect in tests and so the
    mock and live evaluators see exactly the same input.
    """
    # Truncate page text if it's huge — we never want one absurdly long
    # charity page to blow our token budget.
    if len(scanned_text) > MAX_PROMPT_CONTENT_CHARS:
        scanned_text = (
            scanned_text[:MAX_PROMPT_CONTENT_CHARS]
            + f"\n\n[... truncated, {len(scanned_text) - MAX_PROMPT_CONTENT_CHARS:,} more chars omitted]"
        )

    # Use the prose formatter (task #121) — same rationale as the
    # advertised side. Strips the matcher block + duplicate fields,
    # ~60% reduction on the brief portion.
    candidate_block = format_brief_for_claude(candidate)

    return f"""You are helping match a candidate to UK trustee opportunities for the Step \
on Board programme. You will be shown text scraped from one charity's website. \
Your job is to determine whether the pages contain real evidence of an open \
trustee vacancy that genuinely fits the candidate.

Important rules:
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
{SKILLS_RULE}{GEOGRAPHY_RULE}{BESPOKE_RULE}- Only return has_evidence: true if there is a CONCRETE statement of a current \
trustee opening — for example a recruitment page, a "we are looking for trustees" \
statement, an explicit vacancy ad, or a clearly dated board-recruitment notice.
- Do NOT speculate. If the pages talk about the charity's mission, donate or \
volunteer in non-trustee ways, or just list current trustees, that is NOT \
evidence of an opening.
- If a closing date is mentioned, capture it as a string. Prefer ISO \
(YYYY-MM-DD) when the year is explicit. If only a day-and-month is given \
(e.g. "Sunday 10 May", "31st May"), return that string verbatim — our \
post-processor can resolve the year. If only a relative phrase is given \
(e.g. "applications open until further notice", "ongoing"), return null.
- match_score is 0-10 for how well the role fits the candidate's skills, \
interests, and geography. Use this rubric — it is shared with the \
advertised matcher so the researcher sees one consistent scale across \
both lists. The cause-alignment cap above applies on top of the \
rubric (a misaligned-cause role cannot exceed 5/10 no matter what):
    0-2 = no reasonable connection; surface only if list is short
    3-4 = misaligned cause + weak skill fit
    5-6 = misaligned or weak cause (HARD CAP regardless of other strengths)
    7-8 = strong cause + the skills the charity asks for + workable geography, with at most one of these merely adequate
    9-10= EVERYTHING lines up: cause, the specific skills asked for, live vacancy, geography/attendance and any strict criteria
Do NOT exceed 10. If you find yourself wanting to score higher than 10, \
use 10 and explain why in match_rationale.
- CRITICAL — vacancy-evidence cap (task #169): A score above 6/10 \
requires CLEAR EVIDENCE of a live or imminent trustee vacancy — a \
current ad, a posting dated within the last 3 months, "we are seeking \
trustees in [year]", or a specific named board-recruitment campaign. \
If you ONLY find standard governance text ("trustees are elected at \
our AGM", "interested candidates should check our vacancies page", \
general invitations to apply someday) WITHOUT a specific current \
opening, the score MUST cap at 6/10 regardless of how strong the \
cause/location/skill fit is. The point of this matcher is to surface \
ACTIONABLE opportunities, not aspirational ones. A perfect \
cause+location+skill match for a charity with no current opening is \
at best a 6 — it tells the researcher "monitor this one", not "send \
the candidate".
- CRITICAL — saturated board (task #169): If the charity's current \
board ALREADY contains a trustee with the candidate's primary skill \
or background (e.g. another lawyer when candidate is a lawyer, \
another accountant when candidate is an accountant, another marketing \
director when candidate is in marketing), this is NOT a positive \
signal. Boards generally need skills they are MISSING, not duplicates \
of what they already have. Treat this as a small NEGATIVE (subtract \
1-2 points) UNLESS the charity has explicitly said they want more \
of that profile (e.g. "we want to expand our legal sub-committee"). \
Do NOT frame it as "this validates the candidate fits" — that \
reasoning is backwards.
- Also return a `vacancy_evidence` field with the value `"live"`, \
`"implied"`, or `"none"` matching the strength of vacancy evidence \
you found:
    "live"    = a specific current vacancy ad, posting, recruitment \
campaign, or dated call for trustee applications
    "implied" = a governance page that invites applications generally \
(AGM elections, "check our vacancies page", standing invitation) but \
NO specific current opening
    "none"    = no vacancy or trustee-recruitment language found at all
- evidence_quote should be a verbatim short quote from the page (one or two \
sentences max).
- evidence_url should be the exact page URL (look for the "=== PAGE: ..." \
markers in the text below).

Candidate profile:
{candidate_block}

Charity name: {charity_name}

Charity website pages scanned (each delimited by "=== PAGE: <url> ==="):
{scanned_text}

Return your answer as a single JSON object with these fields:
{{
  "has_evidence": bool,
  "evidence_quote": str or null,
  "evidence_url": str or null,
  "closing_date": str or null,
  "role_summary": str or null,
  "match_score": int (0-10),
  "match_rationale": str or null,
  "reason_no_evidence": str or null,
  "vacancy_evidence": "live" | "implied" | "none"
}}
Return ONLY the JSON object, no surrounding prose or markdown.
"""


# -----------------------------------------------------------
# Mock evaluator (heuristic — used until TU's API key arrives)
# -----------------------------------------------------------

# Regex patterns that strongly suggest an active trustee recruitment
# statement. Hits anywhere in the scanned text count.
_VACANCY_LANGUAGE = re.compile(
    r"\b("
    r"looking\s+for\s+(?:new\s+)?trustees?|"
    r"recruiting\s+(?:new\s+)?trustees?|"
    r"trustee\s+(?:vacancy|vacancies|vacancy?\s+open|recruitment|opportunit\w+)|"
    r"(?:apply|applications)\s+(?:for|to\s+become)\s+(?:a\s+)?trustees?|"
    r"join\s+our\s+board|join\s+the\s+board|"
    r"board\s+(?:vacancy|vacancies|recruitment|opportunit\w+)|"
    r"new\s+trustees?\s+(?:wanted|needed|sought)|"
    r"trustees?\s+wanted"
    r")\b",
    re.IGNORECASE,
)

# Closing-date pattern. Catches "closing date 15 June 2026" / "deadline 2026-06-15" etc.
_CLOSING_DATE = re.compile(
    r"(?:closing\s+date|deadline|applications\s+(?:close|by)|apply\s+by)"
    r"\s*(?:is|:)?\s*"
    r"(\d{1,2}[\s/-]\w+[\s/-]\d{4}|\d{4}-\d{2}-\d{2})",
    re.IGNORECASE,
)


def _mock_evaluate(prompt: str, candidate: dict, scan: CharityScanResult) -> EvalResult:
    """Heuristic stand-in for a Claude call.

    Reads the same scanned text Claude would see, applies a couple of
    regex patterns, and returns an EvalResult shaped exactly like the
    live one. Deliberately conservative: false negatives are fine
    (researcher just doesn't see that charity), false positives waste
    researcher time.
    """
    text = scan.combined_text
    if not text:
        return EvalResult(
            charity_name=_charity_name_or_unknown(scan),
            has_evidence=False,
            reason_no_evidence="no page content was successfully fetched",
            mode="mock",
        )

    match = _VACANCY_LANGUAGE.search(text)
    if not match:
        return EvalResult(
            charity_name=_charity_name_or_unknown(scan),
            has_evidence=False,
            reason_no_evidence="no recruitment language matched on scanned pages",
            mode="mock",
        )

    # Pull a short window of context around the match as the "quote".
    start = max(0, match.start() - 80)
    end = min(len(text), match.end() + 120)
    quote = _trim_to_sentence(text[start:end]).strip()

    # Try to find the page URL the match came from by walking the
    # "=== PAGE: <url> ===" markers and seeing which one most recently
    # preceded the match position.
    evidence_url = _page_url_for_offset(text, match.start())

    # Closing date if anywhere in the page text mentions one.
    closing_match = _CLOSING_DATE.search(text)
    closing_date = closing_match.group(1) if closing_match else None

    return EvalResult(
        charity_name=_charity_name_or_unknown(scan),
        has_evidence=True,
        evidence_quote=quote,
        evidence_url=evidence_url,
        closing_date=closing_date,
        role_summary="Trustee role inferred from recruitment language on charity website.",
        match_score=5,  # mock can't assess match quality — use neutral middle
        match_rationale="Mock evaluator: match scoring deferred to live Claude evaluation.",
        mode="mock",
    )


def _page_url_for_offset(text: str, offset: int) -> Optional[str]:
    """Find the most-recent '=== PAGE: <url> ===' marker before `offset`."""
    page_marker = re.compile(r"=== PAGE:\s*(\S+)\s*===")
    last_url = None
    for m in page_marker.finditer(text):
        if m.start() > offset:
            break
        last_url = m.group(1)
    return last_url


def _trim_to_sentence(snippet: str) -> str:
    """Trim a substring to nearest sentence-ish boundaries for cleaner quotes."""
    # Strip the page-marker meta text — quotes should be content only.
    snippet = re.sub(r"===\s*PAGE:\s*\S+\s*===", "", snippet)
    snippet = " ".join(snippet.split()).strip()
    # Trim leading partial sentence
    first_break = re.search(r"[.!?]\s+", snippet[:60])
    if first_break:
        snippet = snippet[first_break.end():]
    # Trim trailing partial sentence
    last_break = list(re.finditer(r"[.!?](?:\s|$)", snippet))
    if last_break:
        snippet = snippet[: last_break[-1].end()]
    return snippet


def _charity_name_or_unknown(scan: CharityScanResult) -> str:
    # The scanner doesn't know the charity name (it's keyed by URL);
    # the orchestrator passes the name through. Fall back to URL host.
    from urllib.parse import urlparse
    netloc = urlparse(scan.homepage.final_url or scan.homepage_url or "").netloc
    return netloc or "unknown charity"


# -----------------------------------------------------------
# Live evaluator (real Claude API call)
# -----------------------------------------------------------

# Used to extract a JSON object from Claude's response if it wrapped the
# answer in markdown fences or added a polite preamble despite our
# "ONLY the JSON object" instruction. Robust by design — the prompt asks
# for clean JSON, but we never want a stray newline to crash the run.
_JSON_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)


def _parse_claude_json(text: str) -> dict:
    """Extract a JSON object from Claude's response text.

    Handles three cases (in order of preference):
    1. The whole response IS the JSON object (the happy path).
    2. The response is wrapped in ```json ... ``` markdown fences.
    3. The response has prose around a JSON object — fall back to
       the first {...} block found.

    Raises RuntimeError with a snippet of the response if no JSON can
    be parsed at all, so the caller can surface a useful error instead
    of a bare JSONDecodeError.
    """
    cleaned = text.strip()

    # Strip ```json / ``` markdown fences if present.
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
    """Return ANTHROPIC_API_KEY or raise a clear error if missing."""
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        raise RuntimeError(
            "ANTHROPIC_API_KEY is not set. Add it to .env in the project "
            "root (see .env example) or export it in your shell before "
            "running with mode='live'."
        )
    return key


def _live_evaluate(
    prompt: str,  # noqa: ARG001 — kept for backwards compat, see note below
    candidate: dict,
    scan: CharityScanResult,
    *,
    model: str = DEFAULT_LIVE_MODEL,
    charity_name: Optional[str] = None,
) -> EvalResult:
    """Real Claude call. Sends the prompt with the static portion
    (instructions + rubric + candidate profile + JSON schema) in
    the `system` parameter, marked for prompt caching (task #120).
    Per-charity content (charity name + scanned web pages) goes in
    the user message so it doesn\'t invalidate the cache.

    The legacy `prompt` argument is preserved for source compatibility
    but no longer used here — the prompt is reconstructed internally
    via `build_system_block_unadv` + `build_user_message_unadv` so the
    split needed for caching is guaranteed.
    """
    client = Anthropic(api_key=_get_api_key())

    name_for_msg = charity_name or _charity_name_or_unknown(scan)
    system_block = build_system_block_unadv(candidate)
    user_message = build_user_message_unadv(name_for_msg, scan.combined_text)

    # One retry if the reply isn't valid JSON (3 Nov 2026).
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
        )

        # Log the call to the audit CSV BEFORE parsing the response — that
        # way we record the cost even if Claude's output is unparseable.
        cache_create = getattr(response.usage, "cache_creation_input_tokens", 0) or 0
        cache_read = getattr(response.usage, "cache_read_input_tokens", 0) or 0
        _log_api_call(
            operation="evaluate",
            charity_name=_charity_name_or_unknown(scan),
            model=model,
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
            cache_creation_input_tokens=cache_create,
            cache_read_input_tokens=cache_read,
        )

        # response.content is a list of content blocks; for our text-in /
        # text-out prompt there's only ever one block.
        text = "".join(
            block.text for block in response.content if hasattr(block, "text")
        )

        try:
            data = _parse_claude_json(text)
            break
        except RuntimeError:
            if attempt:
                raise

    return EvalResult(
        charity_name=_charity_name_or_unknown(scan),
        has_evidence=bool(data.get("has_evidence", False)),
        evidence_quote=data.get("evidence_quote"),
        evidence_url=data.get("evidence_url"),
        closing_date=data.get("closing_date"),
        role_summary=data.get("role_summary"),
        match_score=_clamp_score(data.get("match_score")),
        match_rationale=data.get("match_rationale"),
        reason_no_evidence=data.get("reason_no_evidence"),
        vacancy_evidence=_normalise_vacancy_evidence(
            data.get("vacancy_evidence"),
        ),
        mode="live",
    )


# Defensive clamp on Claude's returned score. The prompt asks for
# 0-10 with explicit anchors and a "do not exceed 10" instruction,
# but LLMs drift. A score of 12 surfacing in the UI on top of an
# advertised list capped at 10 is exactly the inconsistency that
# made the researcher say "the scoring can be confusing". Better to
# clamp silently than ship two scales.
def _clamp_score(raw) -> Optional[int]:
    """Clamp Claude's returned match_score to the canonical 0-10 scale.

    Returns None if the input is None or unparseable as an int — the
    `EvalResult` field is Optional[int] so None is a valid downstream
    value (used when has_evidence is False).
    """
    if raw is None:
        return None
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return None
    if n < 0:
        return 0
    if n > 10:
        return 10
    return n


# Task #169 — restrict vacancy_evidence to the three canonical values
# the prompt asks for. Anything else (None, missing, typo, drift) gets
# normalised to None so the frontend backwards-compat path kicks in.
_VACANCY_EVIDENCE_VALUES = {"live", "implied", "none"}


def _normalise_vacancy_evidence(raw) -> Optional[str]:
    """Coerce Claude's returned vacancy_evidence value to one of
    {"live", "implied", "none"} or None for unknown/missing.

    Defensive: an unknown string is dropped to None rather than passed
    through, so downstream rendering only ever sees the documented
    chip states. Backwards-compatible: callers that don't pass the
    field get None (no chip).
    """
    if raw is None:
        return None
    s = str(raw).strip().lower()
    if s in _VACANCY_EVIDENCE_VALUES:
        return s
    return None


def ping_api(model: str = DEFAULT_LIVE_MODEL) -> dict:
    """Send a minimal request to the Anthropic API as a smoke test.

    Costs roughly $0.0001 — safe to run any time as a "is the key still
    working / are we connected" check. Returns a dict with the model
    used, the response text, and the input/output token counts.
    """
    client = Anthropic(api_key=_get_api_key())
    response = client.messages.create(
        model=model,
        max_tokens=20,
        messages=[
            {"role": "user", "content": "Reply with the single word 'pong'."}
        ],
    )
    text = "".join(
        block.text for block in response.content if hasattr(block, "text")
    )

    cost_usd = _log_api_call(
        operation="ping",
        charity_name="(none)",
        model=model,
        input_tokens=response.usage.input_tokens,
        output_tokens=response.usage.output_tokens,
    )

    return {
        "model": model,
        "response": text.strip(),
        "input_tokens": response.usage.input_tokens,
        "output_tokens": response.usage.output_tokens,
        "cost_usd": cost_usd,
    }


# -----------------------------------------------------------
# Stage 1 — Python text pre-filter
# -----------------------------------------------------------
# Free, instant. If a charity's scraped text doesn't mention any of
# these high-signal phrases, the probability of a current vacancy is
# essentially zero — every real vacancy will use one of these terms
# somewhere on the site. Keyword list is deliberately small and
# specific so the false-negative rate stays tiny.
#
# Why these specifically:
# - "trustee" / "trustees": catches >95% of UK charity vacancy language
# - "board member" / "board members": catches the small minority that
#   prefer the more corporate phrasing
# - "non-executive director" / "non executive director": some
#   charities (especially CIOs and CIC hybrids) use this term
# - "join our board" / "join the board": picks up calls-to-action
#   on charity sites that don't otherwise prominently feature
#   "trustee" on the homepage but do on a "get involved" page

_TRUSTEE_PRESIGNAL_KEYWORDS = (
    "trustee",
    "board member",
    "non-executive director",
    "non executive director",
    "join our board",
    "join the board",
)


def text_mentions_trustee_role(text: Optional[str]) -> bool:
    """Stage 1 of the cascade — pure Python, zero API cost.

    Returns True if the scraped charity text contains any of the
    high-signal trustee/board phrases above. False means the
    matcher can confidently mark this charity as no_evidence
    without spending an API call.

    Conservative by design — better to send a few extra charities
    to Stage 2 than to skip a real match.
    """
    if not text:
        return False
    text_l = text.lower()
    return any(kw in text_l for kw in _TRUSTEE_PRESIGNAL_KEYWORDS)


# -----------------------------------------------------------
# Stage 2 — Haiku triage
# -----------------------------------------------------------

@dataclass
class TriageResult:
    """Output of Stage 2 triage. Cheap shape — just yes/no + a quote
    + an optional reason if Haiku said no. Stage 3 (Sonnet) only
    fires when has_evidence is True.
    """

    has_evidence: bool
    evidence_quote: Optional[str] = None
    reason_no_evidence: Optional[str] = None


def _build_triage_prompt(charity_name: str, scanned_text: str) -> str:
    """Triage prompt sent to Haiku.

    Deliberately MUCH shorter than the full evaluation prompt:
    no candidate brief, no scoring, no rationale — just yes/no + a
    quote. Lower token in, lower token out, faster, cheaper.

    The prompt is calibrated to err on the generous side. We'd
    rather send 5 false-positives to Stage 3 (where Sonnet correctly
    drops them) than miss 1 real vacancy.
    """
    # Trim text to keep input tokens predictable. 8000 chars ≈ 2000
    # tokens, which is plenty to identify clear vacancy language.
    snippet = scanned_text[:8000] if scanned_text else ""

    return (
        "You are reviewing a UK charity's website for evidence of a "
        "CURRENT trustee or board-member vacancy.\n\n"
        f"Charity: {charity_name}\n\n"
        "Website text (extracted from homepage + relevant subpages):\n"
        "---\n"
        f"{snippet}\n"
        "---\n\n"
        "Is there clear evidence on this site of a CURRENT, OPEN trustee "
        "or board-member opportunity? \"Current\" means the role is "
        "open now or in the immediate future — not a historical "
        "mention, not a description of how trustees are appointed in "
        "general, not a list of existing trustees.\n\n"
        "When in doubt about whether language indicates an active "
        "recruitment, lean towards has_evidence=true — a downstream "
        "step will verify with a more thorough check.\n\n"
        "Reply with valid JSON only, no surrounding prose:\n"
        "{\n"
        '  "has_evidence": true | false,\n'
        '  "evidence_quote": "single most relevant sentence from the '
        'text, verbatim, or null if has_evidence is false",\n'
        '  "reason_no_evidence": "one short sentence explaining why '
        'the text shows no current vacancy, or null if has_evidence '
        'is true"\n'
        "}"
    )


def _haiku_triage(
    charity_name: str,
    scan: CharityScanResult,
) -> TriageResult:
    """Stage 2 — quick Haiku call to confirm or deny vacancy evidence.

    Roughly 1/15 the cost of a Sonnet evaluation thanks to the
    smaller prompt + smaller model + smaller output. Logs to the
    same `outputs/api_cost_log.csv` as full evaluations (operation
    column = "triage") so cost analysis can split the totals.
    """
    client = Anthropic(api_key=_get_api_key())
    prompt = _build_triage_prompt(charity_name, scan.combined_text)

    response = client.messages.create(
        model=TRIAGE_MODEL,
        max_tokens=TRIAGE_MAX_TOKENS,
        messages=[{"role": "user", "content": prompt}],
    )

    _log_api_call(
        operation="triage",
        charity_name=charity_name,
        model=TRIAGE_MODEL,
        input_tokens=response.usage.input_tokens,
        output_tokens=response.usage.output_tokens,
    )

    text = "".join(
        block.text for block in response.content if hasattr(block, "text")
    )

    try:
        data = _parse_claude_json(text)
    except Exception:
        # If Haiku ever returns malformed JSON, fail open (treat as
        # has_evidence=True) so the run-through-Sonnet path catches
        # any real match. False-positives at this stage are cheap;
        # false-negatives are not.
        return TriageResult(
            has_evidence=True,
            evidence_quote=None,
            reason_no_evidence=None,
        )

    return TriageResult(
        has_evidence=bool(data.get("has_evidence", False)),
        evidence_quote=data.get("evidence_quote"),
        reason_no_evidence=data.get("reason_no_evidence"),
    )


# -----------------------------------------------------------
# Public entry point
# -----------------------------------------------------------

def evaluate_charity(
    candidate: dict,
    charity_name: str,
    scan: CharityScanResult,
    *,
    mode: str = "mock",
    model: str = DEFAULT_LIVE_MODEL,
    cascade: bool = False,
) -> EvalResult:
    """Evaluate one charity's scanned pages against one candidate's profile.

    `mode` is "mock" (default — free, no network) or "live" (real
    Claude call, billed to the workspace whose key is in `.env`).
    The `model` argument is only used at the final Sonnet stage
    and defaults to Sonnet 4.6 for cost reasons.

    Cascade (live mode only, default OFF as of May 2026):

      Stage 1 — Python text pre-filter
        If the scraped text doesn't mention "trustee" / "board
        member" / similar, return no_evidence immediately. Free.
      Stage 2 — Haiku triage
        Cheap yes/no check. If Haiku says no, return no_evidence.
      Stage 3 — Sonnet full evaluation
        Only runs on charities Haiku flagged as having evidence.

    The cascade was tried in early May 2026 and reverted: A/B
    testing on the Casey candidate (cascade vs full Sonnet on the
    same 994-charity pool) showed Stage 1's regex was blind to
    small charities that use "committee member" instead of
    "trustee" (legally equivalent in small UK charities), and
    Stage 2's Haiku triage lost a score-9 top match (THE CYBER
    TRUST) because the recruitment text fell outside Haiku's
    8K-char input window. Premium positioning of the tool — "we
    find what others miss" — can't tolerate either of those
    failure modes for the few pounds saved per fresh candidate.

    The cascade implementation is preserved (and unit-tested) so
    we can revive it in future once Stage 1's vocabulary and
    Stage 2's input window are smarter. Pass `cascade=True`
    explicitly to opt back in. Default behaviour: full Sonnet
    on every reachable charity.
    """
    prompt = build_prompt(candidate, charity_name, scan.combined_text)

    if mode == "mock":
        result = _mock_evaluate(prompt, candidate, scan)
    elif mode == "live":
        if cascade:
            # ---- Stage 1: Python pre-filter ----
            if not text_mentions_trustee_role(scan.combined_text):
                return EvalResult(
                    charity_name=charity_name,
                    has_evidence=False,
                    reason_no_evidence=(
                        "No mention of 'trustee', 'board member' or related "
                        "vocabulary in the scanned pages — skipped by "
                        "Python pre-filter (Stage 1)."
                    ),
                    mode="live (pre-filter)",
                )

            # ---- Stage 2: Haiku triage ----
            triage = _haiku_triage(charity_name, scan)
            if not triage.has_evidence:
                return EvalResult(
                    charity_name=charity_name,
                    has_evidence=False,
                    reason_no_evidence=(
                        triage.reason_no_evidence
                        or "Haiku triage found no current vacancy evidence "
                        "(Stage 2)."
                    ),
                    mode="live (haiku-triage)",
                )

        # ---- Stage 3: Sonnet full evaluation ----
        result = _live_evaluate(prompt, candidate, scan, model=model, charity_name=charity_name)
    else:
        raise ValueError(f"unknown mode: {mode!r} (expected 'mock' or 'live')")

    # Always overwrite charity_name with the caller-supplied one — the
    # caller knows the proper Charity Commission name; the evaluator
    # only knows the URL.
    result.charity_name = charity_name
    return result


# -----------------------------------------------------------
# CLI for solo testing
# -----------------------------------------------------------

def _load_robin() -> dict:
    """Pull Robin's profile from src/main.py without requiring it to be a package."""
    # Add src/ to sys.path so we can import main.py directly when running
    # this file as a script.
    import os
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from main import ROBIN
    return ROBIN


def _run_ping() -> None:
    """Handle the --ping CLI flag: tiny smoke test against the API."""
    print("Sending minimal test request to the Anthropic API...")
    print(f"  Model: {DEFAULT_LIVE_MODEL}")
    try:
        result = ping_api()
    except Exception as exc:
        print(f"  ERROR: {type(exc).__name__}: {exc}")
        sys.exit(2)

    print(f"  Response: {result['response']!r}")
    print(f"  Tokens:   {result['input_tokens']} in, {result['output_tokens']} out")
    print(f"  Cost:     ${result['cost_usd']:.6f}")
    print(f"  Logged:   {API_COST_LOG}")
    print()
    print("API connectivity OK.")


def _run_cost_summary() -> None:
    """Handle the --cost-summary CLI flag: print a summary of the cost log."""
    if not API_COST_LOG.exists():
        print(f"No cost log yet at {API_COST_LOG}.")
        print("Run --ping or --live first to generate one.")
        return

    with API_COST_LOG.open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))

    if not rows:
        print(f"Cost log at {API_COST_LOG} is empty.")
        return

    total_in = sum(int(r["input_tokens"]) for r in rows)
    total_out = sum(int(r["output_tokens"]) for r in rows)
    total_usd = sum(float(r["cost_usd"]) for r in rows)

    by_model: dict[str, list] = {}
    for r in rows:
        m = r["model"]
        by_model.setdefault(m, [0, 0, 0, 0.0])
        by_model[m][0] += 1
        by_model[m][1] += int(r["input_tokens"])
        by_model[m][2] += int(r["output_tokens"])
        by_model[m][3] += float(r["cost_usd"])

    by_op: dict[str, list] = {}
    for r in rows:
        op = r["operation"]
        by_op.setdefault(op, [0, 0.0])
        by_op[op][0] += 1
        by_op[op][1] += float(r["cost_usd"])

    print(f"=== API cost summary ({API_COST_LOG}) ===")
    print(f"  Calls:         {len(rows)}")
    print(f"  Date range:    {rows[0]['timestamp']}  →  {rows[-1]['timestamp']}")
    print(f"  Input tokens:  {total_in:>10,}")
    print(f"  Output tokens: {total_out:>10,}")
    print(f"  Total cost:    ${total_usd:.4f}")
    print()
    print("  By operation:")
    for op, (calls, cost) in sorted(by_op.items()):
        print(f"    {op:<12} {calls:>4} calls   ${cost:.4f}")
    print()
    print("  By model:")
    for m, (calls, in_t, out_t, cost) in sorted(by_model.items()):
        print(f"    {m:<28} {calls:>4} calls   {in_t:>8,} in   {out_t:>6,} out   ${cost:.4f}")


def main() -> None:
    # --ping: cheap API connectivity smoke test.
    if "--ping" in sys.argv:
        _run_ping()
        return

    # --cost-summary: read the audit CSV and print totals.
    if "--cost-summary" in sys.argv:
        _run_cost_summary()
        return

    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    flags = {a for a in sys.argv[1:] if a.startswith("--")}

    if not args:
        print("Usage:")
        print("  python src/claude_evaluator.py <charity-url> [charity-name] [--live]")
        print("  python src/claude_evaluator.py --ping")
        print("  python src/claude_evaluator.py --cost-summary")
        print()
        print("Examples:")
        print("  python src\\claude_evaluator.py www.theatre-centre.co.uk \"Theatre Centre Limited\"")
        print("  python src\\claude_evaluator.py www.theatre-centre.co.uk \"Theatre Centre Limited\" --live")
        sys.exit(1)

    url = args[0]
    charity_name = args[1] if len(args) > 1 else url
    mode = "live" if "--live" in flags else "mock"

    candidate = _load_robin()
    print(f"Candidate: {candidate['name']}")
    print(f"Charity:   {charity_name}")
    print(f"URL:       {url}")
    print(f"Mode:      {mode}{' (real Claude call, billed)' if mode == 'live' else ' (free)'}")
    print()
    print("Scanning website...")
    scan = scan_charity(url)

    if not scan.has_any_content:
        print(f"  No pages fetched successfully ({scan.homepage.error}).")
        sys.exit(2)

    print(f"  Homepage + {len(scan.subpages)} subpages, {len(scan.combined_text):,} chars total.")
    print()
    print(f"Evaluating ({mode} mode)...")
    result = evaluate_charity(candidate, charity_name, scan, mode=mode)

    print()
    print("=== Result ===")
    print(result.to_json())


if __name__ == "__main__":
    main()
