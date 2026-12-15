"""
Trustee Matcher candidate profiles.

Each candidate is a dict with two layers:

- The narrative profile (`name`, `interests`, `preferences`, ...)
  goes verbatim into Claude's evaluation prompt for the
  unadvertised pipeline. The richer the better — this is where
  the bespoke quality lives.
- The `matcher` sub-dict carries the regex patterns the
  *advertised* pipeline uses for filtering and scoring. Each
  pattern is a raw string compiled once at startup. Keeping it
  on the candidate row means swapping candidates is a config
  change, not a code change.

Adding a new candidate (M1.1 phase 4 will move this to a DB-driven
form):

    1. Define a new <NAME> dict here mirroring ROBIN's shape.
    2. Add the new id → dict mapping in `_CANDIDATES` at the
       bottom of this file.
    3. The matcher CLI's `--candidate <id>` flag picks it up.

The verbatim Step on Board briefing for Robin lives at
`docs/candidate_robin.md` as the source of truth; the dict
below is the operational copy. Casey is the cyber-security
validation candidate — full provenance in
`docs/considerations.md`.
"""

# -----------------------------------------------------------
# Candidate profile - Robin (Step on Board, used with consent)
# Source of truth: docs/candidate_robin.md
# -----------------------------------------------------------

ROBIN = {
    "name": "Robin",
    "age": 54,
    "anticipated_retirement_age": 60,
    "current_role": "Big Four partner, international tax specialist",
    "home_location": {
        "town": "Woking",
        "region": "Surrey",
        "country": "England",
    },
    "skills": [
        "international tax",
        "finance",
        "law",
        "risk management",
        "governance",
        "complex project management",
        "client-facing leadership",
        "senior corporate leadership",
    ],
    "interests": {
        "primary_cause": "performing arts",
        "sub_areas": ["theatre", "music", "performing arts education"],
        "specific_focus": (
            "performing arts charities that support education — "
            "particularly those that encourage young people to dare to "
            "launch a professional career in the performing arts "
            "(drama schools, conservatoires, training programmes, "
            "professional pathway initiatives)"
        ),
        "personal_passion": (
            "music — Robin is himself a classical singer and soloist "
            "performing to a high amateur standard"
        ),
    },
    "trustee_experience": [
        "trustee of two small performing arts / music charities",
        (
            "previously resigned from one trusteeship over concerns about "
            "personal and firm reputation — the board involved a charismatic "
            "founder-trustee whom others found hard to challenge. "
            "Has therefore seen first-hand what poor governance looks like "
            "and can recognise the warning signs."
        ),
    ],
    "personal_context": [
        "keen amateur musician",
        "member of his firm's senior partner forum",
        "family commitments at home",
    ],
    "preferences": {
        "size_preference": (
            "small to mid-size charity preferred for next role; less "
            "well-known is fine. Prestige is far less a driver than "
            "potential for impact."
        ),
        "trajectory": (
            "10-year path towards a trusteeship of a major performing arts "
            "charity, potentially via more than one step. First (next) "
            "step may well be in a less well-known charity."
        ),
        "values": (
            "impact over prestige; will not actively seek out a charity in "
            "crisis but is not averse to one that recognises the need for "
            "major change"
        ),
        "committee_willingness": (
            "willing to serve on a finance committee, but not in a "
            "hands-on bookkeeping role — and explicitly NOT a "
            "Treasurer-titled position (Treasurer roles at small "
            "charities are typically hands-on bookkeeping)"
        ),
        "personality_in_group_settings": (
            "contemplative; typically contributes <10% of discussion; "
            "stabilising, thoughtful, consigliere style; avoids conflict "
            "where possible; may ask focusing questions, defer to a 1:1, "
            "or revert at next meeting; never disruptive — but takes time "
            "to be recognised as influential in a new setting"
        ),
    },
    "geography": {
        "primary": "South East England",
        "willing_to_travel_to": [
            "Birmingham",   # grew up in Solihull — real connections, not just preference
            "Leeds",
            "Manchester",
            "Edinburgh",
        ],
        "in_person_required": True,
        "travel_rationale": (
            "family and business connections in these cities — willing to "
            "travel for the right appointment, expecting reasonable "
            "in-person presence"
        ),
    },
    # Hard exclusions on role title — the matcher drops any role
    # whose title contains one of these keywords. Used for hard
    # candidate preferences that aren't a "scoring" question, just
    # a "no thanks" filter. Each entry is a case-insensitive
    # substring match against the role title.
    "avoid_role_titles": [
        "treasurer",   # researcher confirmed Robin does not want
                       # a Treasurer role — typically hands-on
                       # bookkeeping at small charities, which his
                       # original brief already ruled out
    ],
    "summary": (
        "An experienced tax specialist partner, generalist senior "
        "corporate leader, trustee of two small music charities and "
        "keen amateur musician. Brings a most unusually rounded "
        "body of experience — including a strong eye for good governance "
        "— to any charity in his chosen field."
    ),
    # -----------------------------------------------------------
    # Advertised-matcher config (regex patterns + scoring weights)
    # -----------------------------------------------------------
    # Every keyword pattern is a raw regex string compiled once at
    # match_advertised startup. Authoring them here (rather than
    # hardcoded in match_advertised.py) means a new candidate is a
    # config change, not a code change.
    "matcher": {
        # Shortlist filter — used by filter_charities.py (unadvertised
        # pipeline) to narrow the CCEW/OSCR/CCNI registers down to a
        # focused per-candidate shortlist BEFORE website scanning.
        # Tighter filters here = smaller shortlist = lower Claude API
        # spend on the live unadvertised run.
        "shortlist_filter": {
            # Match charity NAMES — pulls in any charity whose name
            # mentions Robin's interest area.
            "name_keywords": (
                r"\b(?:"
                r"theatre|theater|"
                r"music|musical|"
                r"drama|"
                r"dance|dancing|"
                r"performing\s+arts?|"
                r"orchestra|orchestral|"
                r"choir|choral|chorus|"
                r"ballet|"
                r"opera|operatic|"
                r"shakespeare|shakespearian|"
                r"jazz|"
                r"symphony|"
                r"arts|"
                r"brass|"
                r"festival|"
                r"ensemble|"
                r"philharmonic|"
                r"chamber|"
                r"conservatoire|"
                r"concert|"
                r"recital|"
                r"vocal|vocals|voice|singers|singing|"
                r"string"
                r")\b"
            ),
            # Match Charity Commission geographic_area_description fields.
            "geo_keywords": (
                r"\b(?:"
                r"south\s*east|"
                r"surrey|kent|sussex|hampshire|berkshire|"
                r"buckinghamshire|oxfordshire|isle\s+of\s+wight|"
                r"london|"
                r"birmingham|leeds|manchester|edinburgh|"
                r"throughout\s+england|england\s+and\s+wales|"
                r"united\s+kingdom|throughout\s+uk"
                r")\b"
            ),
            # Charity Commission classification codes to intersect.
            # Empty list / missing key skips the classification filter.
            # Robin: arts charities for young people.
            "classifications": [
                {"type": "What", "code": 109},  # Arts/culture/heritage/science
                {"type": "Who", "code": 201},   # Children/young people
            ],
        },
        "geography": {
            # Reachable: passes the geo filter at all. The big
            # alternation block — South East counties + their
            # commuter towns + the four travel cities + UK-wide
            # signals.
            "reachable": (
                r"\b("
                r"south\s*east|surrey|kent|sussex|hampshire|berkshire|"
                r"buckinghamshire|oxfordshire|isle\s+of\s+wight|"
                r"london|"
                r"guildford|woking|kingston|richmond|reigate|esher|epsom|"
                r"camberley|farnham|leatherhead|redhill|staines|dorking|"
                r"maidstone|canterbury|tunbridge\s+wells|tonbridge|sevenoaks|"
                r"ashford|dartford|gravesend|rochester|chatham|gillingham|"
                r"folkestone|dover|"
                r"brighton|hove|crawley|worthing|eastbourne|chichester|"
                r"horsham|hastings|bognor|lewes|"
                r"reading|slough|bracknell|maidenhead|windsor|newbury|wokingham|"
                r"portsmouth|southampton|winchester|basingstoke|andover|"
                r"farnborough|aldershot|gosport|fareham|"
                r"aylesbury|milton\s+keynes|high\s+wycombe|amersham|chesham|"
                r"oxford|banbury|bicester|abingdon|witney|"
                r"croydon|sutton|wimbledon|twickenham|"
                r"birmingham|solihull|coventry|wolverhampton|"
                r"leeds|bradford|"
                r"manchester|salford|"
                r"edinburgh|"
                r"uk[\s-]?wide|nationwide|across\s+the\s+uk|"
                r"throughout\s+england|england\s+and\s+wales|united\s+kingdom"
                r")\b"
            ),
            # Pure-remote: place doesn't matter (every candidate
            # benefits from the same signal — kept per-candidate for
            # symmetry, but the value is identical across the
            # registry today).
            "remote_only": r"\b(remote|online|virtual|anywhere)\b",
            # Near home: scoring bonus +1 (tighter subset of reachable).
            "near_home": (
                r"\b(south\s*east|surrey|kent|sussex|hampshire|berkshire|"
                r"buckinghamshire|oxfordshire|london)\b"
            ),
            # Travel cities: scoring bonus +1.
            "travel_cities": r"\b(birmingham|solihull|leeds|manchester|edinburgh)\b",
        },
        "scoring": {
            "primary_cause": {
                "pattern": (
                    r"\b("
                    r"theatre|theater|"
                    r"music|musical|"
                    r"drama|"
                    r"dance|dancing|"
                    r"performing\s+arts?|"
                    r"orchestra|orchestral|"
                    r"choir|choral|chorus|"
                    r"ballet|"
                    r"opera|operatic|"
                    r"jazz|symphony|"
                    r"conservatoire|"
                    r"shakespeare"
                    r")\b"
                ),
                "score": 5,
                "label": "performing-arts cause match",
            },
            "secondary_cause": {
                "pattern": (
                    r"\b(arts|culture|cultural|heritage|museum|gallery|creative)\b"
                ),
                "score": 2,
                "label": "broader arts/culture match",
            },
            "focus_area": {
                "pattern": (
                    r"\b("
                    r"education|educational|school|schools|"
                    r"young\s+people|youth|young\s+person|"
                    r"children|child|"
                    r"student|students|college|university|"
                    r"career|careers"
                    r")\b"
                ),
                "score": 3,
                "label": "education / young-people focus",
            },
            "skill_keywords": {
                "pattern": (
                    r"\b("
                    r"finance|financial|treasurer|"
                    r"governance|chair|"
                    r"risk|risk\s+management|"
                    r"tax|taxation|"
                    r"law|legal"
                    r")\b"
                ),
                "max_bonus": 3,
            },
        },
    },
}


# A JANE_DOE dict lived here through M1.1 as a fictional placeholder
# used to demo the multi-candidate UI. Removed once the
# edit/archive/create flows made manual researcher-created
# candidates the right way to explore that — keeping a fictional
# row in the canonical seed risked a researcher mistaking her for
# a real Step on Board candidate during a TU-facing demo.


CASEY = {
    "name": "Casey",
    "current_role": (
        "Senior cyber-security leader with deep experience across "
        "online safety, digital-harm prevention, and policy work"
    ),
    "home_location": {
        "town": "London (placeholder)",
        "region": "Greater London",
        "country": "England",
    },
    "skills": [
        "cyber security",
        "information security",
        "online safety",
        "digital risk",
        "policy",
        "governance",
        "incident response",
    ],
    "interests": {
        "primary_cause": "online safety / digital harm / cyber-security",
        "sub_areas": [
            "child safety online",
            "digital rights",
            "cyber resilience",
        ],
        "specific_focus": (
            "charities where the technical side of online safety / "
            "digital harm is core to the mission, not a side note — "
            "his cyber background is the differentiator"
        ),
        "personal_passion": (
            "long-standing interest in protecting people from "
            "digital-harm vectors (fraud, abuse, mis/disinformation)"
        ),
    },
    "trustee_experience": [
        "previous board / governance experience (carried over from "
        "the original New Candidate form submission)",
    ],
    "personal_context": [
        "PLACEHOLDER seeded brief — refresh via the edit form once "
        "the original details are in front of the researcher",
    ],
    "preferences": {
        "size_preference": (
            "any size where his cyber expertise is genuinely needed; "
            "small charities benefit most from the credibility his "
            "background brings"
        ),
        "trajectory": (
            "experienced governance contributor; not a first trusteeship"
        ),
        "values": "evidence-led decision-making; technical credibility; clear risk framing",
        "committee_willingness": (
            "natural fit for risk / audit / technology committees"
        ),
        "personality_in_group_settings": (
            "calm, technically grounded, comfortable translating "
            "cyber risk into business language for non-technical "
            "boards"
        ),
    },
    "geography": {
        "primary": "London",
        "willing_to_travel_to": [],  # placeholder until refined
        "in_person_required": False,
        "travel_rationale": (
            "London-based per placeholder; refine via edit form"
        ),
    },
    "avoid_role_titles": [
        # Treasurer at small charities is bookkeeping, not what
        # Casey's after — same heuristic as Robin.
        "treasurer",
    ],
    "summary": (
        "A cyber-security senior with online-safety / digital-harm "
        "expertise looking for a UK trusteeship where his technical "
        "credibility shapes how the charity protects people from "
        "digital harm."
    ),
    "matcher": {
        "shortlist_filter": {
            # Charity-name keywords for the unadvertised pipeline.
            # Casey's interest area: cyber, online safety, digital
            # rights, child protection in digital contexts.
            "name_keywords": (
                r"\b(?:"
                r"cyber|cybersecurity|cyber[\s-]?security|"
                r"online[\s-]?safety|"
                r"internet[\s-]?safety|"
                r"digital[\s-]?safety|"
                r"digital[\s-]?harm|"
                r"digital[\s-]?rights|"
                r"information[\s-]?security|"
                r"safer[\s-]?internet|"
                r"online[\s-]?abuse|"
                r"trust[\s-]?and[\s-]?safety"
                r")\b"
            ),
            # London + UK-wide for now. Edit form to refine.
            "geo_keywords": (
                r"\b(?:"
                r"london|greater\s+london|"
                r"throughout\s+england|england\s+and\s+wales|"
                r"united\s+kingdom|throughout\s+uk|uk[\s-]?wide"
                r")\b"
            ),
        },
        "geography": {
            "reachable": (
                r"\b("
                r"london|greater\s+london|hackney|shoreditch|"
                r"camden|islington|southwark|lambeth|wandsworth|"
                r"westminster|kensington|chelsea|hammersmith|"
                r"croydon|sutton|wimbledon|twickenham|richmond|kingston|"
                r"uk[\s-]?wide|nationwide|across\s+the\s+uk|"
                r"throughout\s+england|england\s+and\s+wales|united\s+kingdom"
                r")\b"
            ),
            "remote_only": r"\b(remote|online|virtual|anywhere)\b",
            "near_home": r"\b(london|greater\s+london)\b",
            "travel_cities": r"$.^",  # London-only per placeholder
        },
        "scoring": {
            "primary_cause": {
                "pattern": (
                    r"\b("
                    r"cyber|cybersecurity|cyber[\s-]?security|"
                    r"online[\s-]?safety|internet[\s-]?safety|"
                    r"digital[\s-]?safety|digital[\s-]?harm|"
                    r"information[\s-]?security|infosec|"
                    r"trust[\s-]?and[\s-]?safety"
                    r")\b"
                ),
                "score": 5,
                "label": "cyber / online-safety match",
            },
            "secondary_cause": {
                "pattern": (
                    r"\b("
                    r"safeguarding|"
                    r"child\s+protection|"
                    r"digital[\s-]?rights|"
                    r"online[\s-]?abuse|"
                    r"misinformation|disinformation|"
                    r"digital[\s-]?inclusion"
                    r")\b"
                ),
                "score": 2,
                "label": "adjacent digital-harm match",
            },
            "focus_area": {
                "pattern": (
                    r"\b("
                    r"technology|technical|tech|"
                    r"data|digital|"
                    r"risk|audit|"
                    r"policy|advocacy"
                    r")\b"
                ),
                "score": 3,
                "label": "technical / risk / policy focus",
            },
            "skill_keywords": {
                "pattern": (
                    r"\b("
                    r"cyber|security|risk|"
                    r"audit|compliance|"
                    r"governance|chair|"
                    r"technology|technical|"
                    r"policy|incident\s+response"
                    r")\b"
                ),
                "max_bonus": 3,
            },
        },
    },
}


# -----------------------------------------------------------
# Candidate registry
# -----------------------------------------------------------

_CANDIDATES = {
    "robin": ROBIN,
    "casey": CASEY,
}


def _try_load_from_db(candidate_id: str) -> dict | None:
    """Attempt to load a candidate's full brief from the database.

    Returns None if the DB isn't reachable from this process
    (e.g. tests that don't set up the schema), the row doesn't
    exist, or the matcher_profile_json column is null.

    **What "full brief" means** (task #54, May 2026):

    The dict returned here is what gets serialised into the Sonnet
    prompt — both pipelines (advertised + unadvertised) dump it as
    JSON for Claude to read. To match the richness that hardcoded
    robin/casey in `_CANDIDATES` have, we need to include not just
    the matcher config (`matcher_profile_json`) but also the
    natural-language narrative:

      - `facts`    — quick key-value pairs (Looking for, Lives in,
                     Will travel to, Avoid, Brings) from the
                     simplified brief form
      - `sections` — narrative paragraphs (Motivation, Skills they
                     bring, Working style, Personal)

    Without these, a form-created candidate's brief is just
    `{name, headline, avoid_role_titles, matcher}` — Claude has
    almost no context to reason with. With them, Claude sees the
    same shape of natural-language brief that robin/casey have
    via their hardcoded structured fields.

    Researcher-created candidates only live in the DB — this is the
    bridge that lets matcher CLIs find them with their full brief.
    """
    import os
    import sys

    # Make sure `backend/` is on sys.path so `from app.db import ...`
    # resolves regardless of how this module was launched (matcher
    # CLI from project root, FastAPI worker, pytest, etc.).
    here = os.path.dirname(os.path.abspath(__file__))
    backend_dir = os.path.dirname(os.path.dirname(here))
    if backend_dir not in sys.path:
        sys.path.insert(0, backend_dir)

    try:
        from app.db import get_sessionmaker
        from app.db.models import Candidate as CandidateModel
    except ImportError:
        return None

    try:
        SessionLocal = get_sessionmaker()
        with SessionLocal() as db:
            row = db.get(CandidateModel, candidate_id.lower())
            if row is None:
                return None

            matcher_profile = row.matcher_profile_json or {}

            # Merge the natural-language brief on top. The matcher
            # config is at the top level (name, headline, matcher),
            # so spread it first, then add facts/sections as
            # dedicated keys. Claude reads the whole JSON object —
            # field order doesn't matter to the model.
            brief = {
                **matcher_profile,
                "facts": row.facts_json or [],
                "sections": row.sections_json or [],
            }
            # Make sure name/headline are set even if matcher_profile
            # didn't carry them (defensive — older seed rows might
            # have an incomplete profile).
            brief.setdefault("name", row.name)
            brief.setdefault("headline", row.headline)
            return brief
    except Exception:
        # DB connection failure (no DATABASE_URL configured, schema
        # missing, etc.) — fall back silently to the in-memory
        # registry rather than crashing the matcher CLI.
        return None


def get_candidate(candidate_id: str) -> dict:
    """Return the candidate profile dict for a given ID.

    Lookup order (DB first — see below):
      1. The database `matcher_profile_json` column for this id.
         This is the source of truth for everything the researcher
         can edit via the form. Built-in candidates (Robin,
         Casey) get their initial profile copied into this column on
         seed, so the DB read returns the right values for them too.
      2. The in-memory `_CANDIDATES` registry. Fallback used by
         tests that don't set up the schema and by ad-hoc CLI
         invocations on environments where `DATABASE_URL` isn't
         configured.

    History note: this function used to check the in-memory registry
    FIRST and only fall back to the DB. That was correct when only
    researcher-created candidates lived in the DB; the edit endpoint
    (M1.1.5) made the DB authoritative for all candidates, so the
    order had to flip. Otherwise edits to Robin/Casey updated
    the DB row but the matcher kept reading the old hardcoded dict.

    Raises KeyError with a helpful message if neither source has it.
    The matcher CLI surfaces that as a clean error rather than a
    Python traceback.
    """
    cid = candidate_id.lower()

    db_profile = _try_load_from_db(cid)
    if db_profile is not None:
        return db_profile

    if cid in _CANDIDATES:
        return _CANDIDATES[cid]

    known = ", ".join(sorted(_CANDIDATES.keys()))
    raise KeyError(
        f"Unknown candidate id {candidate_id!r}. Known built-ins: {known}. "
        f"Researcher-created candidates need a populated "
        f"matcher_profile_json column in the candidates table."
    )


def list_candidate_ids() -> list[str]:
    """List of registered candidate IDs (alphabetical), combining
    the in-memory built-ins with any researcher-created candidates
    in the database.
    """
    ids = set(_CANDIDATES.keys())
    # DB-side: optional. If unreachable, just return built-ins.
    import os
    import sys

    here = os.path.dirname(os.path.abspath(__file__))
    backend_dir = os.path.dirname(os.path.dirname(here))
    if backend_dir not in sys.path:
        sys.path.insert(0, backend_dir)

    try:
        from app.db import get_sessionmaker
        from app.db.models import Candidate as CandidateModel

        SessionLocal = get_sessionmaker()
        with SessionLocal() as db:
            rows = db.query(CandidateModel.id).all()
            ids.update(r[0] for r in rows)
    except Exception:
        pass

    return sorted(ids)


def main() -> None:
    """Entry point - prints the candidate profile to confirm setup."""
    print("=" * 60)
    print("TRUSTEE MATCHER - MILESTONE 0")
    print("=" * 60)
    print(f"Matching for:    {ROBIN['name']}, age {ROBIN['age']}")
    print(f"Lives in:        {ROBIN['home_location']['town']}")
    print(f"Primary cause:   {ROBIN['interests']['primary_cause']}")
    print(f"Specific focus:  {ROBIN['interests']['specific_focus'][:80]}...")
    print(f"Skills:          {', '.join(ROBIN['skills'][:3])}, ...")
    print(f"Will travel to:  {', '.join(ROBIN['geography']['willing_to_travel_to'])}")
    print("=" * 60)


if __name__ == "__main__":
    main()
