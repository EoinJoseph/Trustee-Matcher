"""
Scoring rules shared by both evaluators, plus the rubric version that
the score caches are keyed on.

RUBRIC_VERSION (3 Nov 2026)
---------------------------

The eval caches were keyed only on (brief, role/website content). When
the scoring rules changed (cause-primary #178, skill-needs cap #181,
both June 2026), cached rows for unchanged briefs and roles kept their
OLD scores, so researchers saw a mix of old- and new-rubric scores.

Both caches now mix this string into their brief hash. Bump it
whenever a prompt or rubric change should re-score everything. The
next run after a bump is a cold cache (roughly £0.003 a role on the
recruiter-websites side), then caching resumes as normal.
"""

import os

RUBRIC_VERSION = "2026-11-11.bespoke2"

# Models (3 Nov 2026). Sonnet 5.5 replaces Sonnet 4.6 for scoring: newer
# and a third cheaper ($2/$10 vs $3/$15 per MTok, cache reads $0.10 vs
# $0.30). Haiku 5.5 replaces Haiku 4.5 for keyword expansion: 10x
# cheaper, and Haiku 4.5 was past its earliest retirement date
# (15 Oct 2026). Override either with an env var to A/B on the bench.
DEFAULT_SCORING_MODEL = "claude-sonnet-5-5"
DEFAULT_FAST_MODEL = "claude-haiku-5-5"


def scoring_model() -> str:
    """Model that scores roles and charity websites (SCORING_MODEL)."""
    return os.environ.get("SCORING_MODEL", "").strip() or DEFAULT_SCORING_MODEL


def fast_model() -> str:
    """Model for keyword expansion and triage (FAST_MODEL)."""
    return os.environ.get("FAST_MODEL", "").strip() or DEFAULT_FAST_MODEL


# Added 3 Nov 2026. Researcher feedback: matches "giving the wrong
# locations". The old prompts weighted geography at ~15% and told the
# model an awkward location was "not a deal-breaker", so an in-person
# board in Norwich could score 8/10 for a London-only candidate.
GEOGRAPHY_RULE = """- CRITICAL — Geography cap: Work out where board meetings actually happen, from the location field AND the description (a blank or generic location field often hides a town in the text). Compare it with the places the candidate says they want roles in (their Locations / Lives / travel lines).
    - In person somewhere the candidate has NOT named, with no remote or hybrid option stated → the score MUST CAP at 3/10. Say so in the rationale, e.g. Meetings are in person in Norwich; the candidate wants London roles.
    - Remote, online or hybrid attendance stated, or the candidate said UK-wide / anywhere / remote → no cap from this rule.
    - Inside a named place counts as a match: a London borough, district or postcode (Camden, Croydon, Hackney, SE1, EC2) IS London; a town inside a named county or region counts for that county or region.
    - Neighbouring areas the candidate did NOT name (Kent or Surrey for a London-only candidate) are NOT a match unless remote or hybrid attendance is offered.
    - Location genuinely unknown (nothing in the location or description) → no cap, but set location_fit to "low" and add "Location not stated" to red_flags.
This rule only ever LOWERS a score. The cause-alignment and skill-needs caps still apply on top.
"""


# Tightened 3 Nov 2026 (replaces the task #181 cap of 6). Jane Doe: matches
# must be bespoke; she doesn't want to see roles where the skills don't
# really align. The screen hides anything under 6/10, so the old cap of 6
# still showed mismatches as 60% matches. A cap of 4 hides them by default
# (the "show weaker matches" toggle still reveals them).
SKILLS_RULE = """- CRITICAL — Skills must genuinely align: If the role, advert or charity website names the skills or experience it is recruiting for (e.g. 'we are looking for fundraising experience', 'skills sought: HR, marketing', 'particularly seeking a lawyer'), the candidate must CLEARLY bring at least one of the MAIN skills named. If they do not → the score MUST CAP at 4/10, however well the cause fits.
    - Judge real skills, not loose overlap. "Leadership", "logical mind" or "strategy" does NOT satisfy a need for fundraising, HR, legal, education, social care, teaching or marketing experience.
    - Generic board skills (governance, strategy) only count when the advert itself asks mainly for governance or strategy.
    - When the advert lists many skills, one clear match on a main skill is enough (e.g. advert wants "marketing, PR, finance, governance"; candidate is a finance professional → aligns).
    - Sector insight counts as a skill need: "insight from children's social care or the state education system" needs a candidate who has worked in that sector.
    - The advert or website names no particular skills (generic "experienced trustees welcome") → this rule does not apply.
Examples:
    - Needs "HR and fundraising"; candidate brings financial management, operational risk → CAP at 4.
    - Needs "fundraising events, mentoring, teaching, social care"; candidate brings finance, data analysis → CAP at 4.
    - Needs "education or social care sector insight"; candidate brings analytical skills and inclusive leadership → CAP at 4.
    - Needs "a trustee with a financial background"; candidate is a finance director → aligns, no cap.
When this rule applies, the rationale MUST name the mismatch, e.g. The charity wants fundraising and HR experience; the candidate brings financial management. It only ever LOWERS a score; any lower cap from the other rules still wins.
"""


# Added 3 Nov 2026 after a bench run crashed on a reply with unescaped
# double quotes inside match_rationale. Appended to the user message on
# the one retry a scorer makes when a reply isn't valid JSON.
JSON_RETRY_NOTE = (
    "\n\nIMPORTANT: your previous reply was not valid JSON. Reply with ONLY the JSON object. "
    "Never put double quotes inside a text value; use single quotes instead."
)


# 11 Nov 2026. Jane Doe: "If it doesn't match everything it should be
# lower, needs accuracy", and the matcher missed skills adverts state
# plainly because it only saw listing teasers. Recruiter-website roles
# now carry the full advert and any role pack (advert_reader.py), in
# labelled sections. This rule tells the scorer to read all of it and
# to reserve high scores for roles where everything lines up.
BESPOKE_RULE = """- CRITICAL — Read everything, then score strictly. The role text may contain labelled sections: [Listing summary], [Full advert] and [Role pack / charity page: ...]. Requirements, skills, location and closing dates stated in ANY section count. Look hard for the skills, experience and sector knowledge the charity is asking for before deciding; never say a role has no description or names no skills if any section states them.
    - 9-10 only when EVERYTHING lines up: the cause, the specific skills the charity asks for, location/attendance, and any strict criteria. These are the roles the researcher should send today.
    - 7-8 when everything important lines up but one thing is merely adequate (e.g. a neighbouring cause, or skills that fit the board generally rather than the named need).
    - If one important dimension is clearly weak (cause only loosely related, skills only partly overlapping, travel awkward), the score MUST NOT exceed 6, even if the rest is excellent.
    - If the role text is too thin to judge what the charity needs (title and a sentence, nothing else), do not guess upwards: cap at 6 and add a red flag saying the advert needs reading in full.
    - The other caps (cause 5, skills 4, geography 3, strict criteria 0) still apply and always win when lower.
"""
