"""
Seed data — candidate briefs.

Each `*_BRIEF` dict mirrors the structure of the
`candidate_<name>.md` doc and is loaded into the candidates table
at backend startup via `seed_all()`. Idempotent — inserts a row if
missing, refreshes the brief fields if it exists, never touches
created_at.

Adding a new candidate is a four-step recipe:
    1. Add a new <NAME>_BRIEF dict here.
    2. Append it to the list iterated by `seed_all()` below.
    3. Drop the matcher's CSV at the path the dict's
       `matches_csv_path` points at (or wait for the matcher to
       generate it).
    4. Restart the backend so the lifespan hook re-runs the seed.

Past 3-4 candidates this should move to a YAML/JSON loader rather
than expanding this file forever. Currently seeded: Robin (real,
the canonical end-to-end candidate the matcher was originally built
around) and Casey (real, used as the matcher-quality validation
baseline — see docs/considerations.md for the full-Sonnet output
that any future cost-optimisation has to beat).

A fictional "Jane Doe" placeholder lived here through M1.1 to demo the
multi-candidate UI; she was removed once the edit/archive/create
flows made manual researcher-created candidates the right way to
explore that UI.
"""

from __future__ import annotations

from typing import Optional

from sqlalchemy.orm import Session

from app.db.models import Candidate, DoNotSeed

ROBIN_BRIEF: dict = {
    "id": "robin",
    "name": "Robin",
    "headline": (
        "Aged 54, Big Four international tax partner planning a phased "
        "retirement at 60. Looking to bridge his career into a mix of "
        "part-time tax advisory work and trusteeships building on his "
        "existing experience with two small performing-arts charities."
    ),
    "facts": [
        {
            "label": "Looking for",
            "value": (
                "Performing-arts charity (theatre and music), preferably "
                "supporting young people into careers in the arts"
            ),
        },
        {"label": "Lives", "value": "Woking (Surrey)"},
        {
            "label": "Will travel to",
            "value": "Birmingham, Leeds, Manchester, Edinburgh",
        },
        {
            "label": "Avoid",
            "value": (
                "Treasurer roles at small charities (hands-on bookkeeping "
                "he's explicitly ruled out)"
            ),
        },
        {
            "label": "Brings",
            "value": (
                "Senior business leadership, international tax + risk "
                "expertise, governance experience from two small music "
                "charities, keen amateur musician"
            ),
        },
    ],
    "sections": [
        {
            "heading": "Motivation",
            "body": (
                "A route to staying relevant and contributing beyond his "
                "tax career — maintaining intellectual stimulation while "
                "giving something back, and bringing both senior business "
                "leadership and his passion for music into governance "
                "roles. He imagines a 10-year trajectory, perhaps "
                "involving more than one step, into a trusteeship of a "
                "major performing-arts charity. Prestige is far less a "
                "driver than potential for impact."
            ),
        },
        {
            "heading": "Skills he brings",
            "body": (
                "Deep international tax expertise plus the experience of "
                "a well-rounded senior business person who understands "
                "finance, law, and risk management. Comfortable with "
                "risk, including advising clients on tax risk and "
                "mitigation strategies. Recognises that charities operate "
                "with a different risk calibration. Willing to serve on "
                "a finance committee."
            ),
        },
        {
            "heading": "Working style",
            "body": (
                "Contemplative — typically contributes less than 10% of "
                "group discussion, but his interventions, once he's "
                "absorbed and reflected, are influential and well-valued. "
                "Never dominant, generally avoids conflict, finds his "
                "voice through focused questions, one-to-ones, or "
                "returning to a topic at the next meeting. A consigliere "
                "rather than a disruptor."
            ),
        },
        {
            "heading": "Personal",
            "body": (
                "Maintains a parallel role "
                "as a classical singer and soloist performing to a high "
                "amateur standard."
            ),
        },
    ],
    "matches_csv_path": "outputs/robin_matches.csv",
    "advertised_matches_csv_path": "outputs/robin_advertised_matches.csv",
}


def _matcher_profile_for(candidate_id: str) -> Optional[dict]:
    """Pull the canonical matcher profile dict from main.py for the
    built-in candidates. Returns None for candidate IDs not in the
    registry — those were researcher-created via the API and have
    their matcher_profile_json populated directly.
    """
    try:
        from app.matcher.main import get_candidate
    except ImportError:
        # Matcher module imports fail in some test contexts that don't
        # have the matcher path on sys.path; that's OK — the seed
        # falls back to None, which the matcher won't read.
        return None

    try:
        return get_candidate(candidate_id)
    except KeyError:
        return None


def _upsert(db: Session, brief: dict) -> Optional[Candidate]:
    """Insert one candidate from a *_BRIEF dict if not already present.

    History note: this used to refresh every field on every call so
    the lifespan hook would sync changes to the *_BRIEF dicts in
    source code. After M1.1.5 added the edit endpoint that became a
    bug — every backend restart would re-seed and silently overwrite
    whatever the researcher had edited. The fix is to make the seed
    insert-only: if the row already exists, leave it alone and let
    the API be the only writer.

    One narrow exception: if the existing row has a NULL
    `matcher_profile_json` AND a profile is now available in the
    in-memory registry, populate it. NULL means "never set", so
    we're not overwriting any researcher edit — we're filling in a
    field the seed previously left blank. Without this exception,
    Casey (re-seeded as a placeholder before he had a registry entry,
    so his profile was NULL) would never become matchable across
    backend restarts even after a code update added his profile.

    Tombstone respect (19 May 2026 — fix for "deleted candidates
    return on deploy"): before inserting a fresh row, check the
    `do_not_seed` table. If the brief's id has a tombstone, the
    seed is a no-op — the candidate was hard-deleted by an admin
    on purpose, and the next deploy must not undo that. To
    bring a tombstoned seed back, delete the tombstone row.

    Net effect:
      - Fresh DB                        → row inserted from defaults.
      - Existing row, populated profile → row left alone (preserves
                                          researcher edits).
      - Existing row, NULL profile      → backfill profile only;
                                          other fields untouched.
      - Tombstoned id                   → no-op; returns None.
      - To reset a seed                 → delete the candidate via
                                          the admin DELETE endpoint
                                          (writes a tombstone), then
                                          to bring it back manually,
                                          delete the tombstone row.
    """
    # Tombstone check — short-circuits before any insert work.
    tombstone = db.get(DoNotSeed, brief["id"])
    if tombstone is not None:
        return None

    candidate = db.get(Candidate, brief["id"])
    if candidate is not None:
        # Narrow carve-out: backfill matcher_profile_json if it's NULL
        # and we now have one in the in-memory registry. Doesn't
        # touch any other field, so researcher edits to name /
        # headline / facts / sections survive untouched.
        if candidate.matcher_profile_json is None:
            profile = _matcher_profile_for(brief["id"])
            if profile is not None:
                candidate.matcher_profile_json = profile
                db.commit()
                db.refresh(candidate)
        return candidate

    matcher_profile = _matcher_profile_for(brief["id"])
    candidate = Candidate(
        id=brief["id"],
        name=brief["name"],
        headline=brief["headline"],
        facts_json=brief["facts"],
        sections_json=brief["sections"],
        matches_csv_path=brief["matches_csv_path"],
        advertised_matches_csv_path=brief.get("advertised_matches_csv_path"),
        matcher_profile_json=matcher_profile,
    )
    db.add(candidate)
    db.commit()
    db.refresh(candidate)
    return candidate


CASEY_BRIEF: dict = {
    "id": "casey",
    "name": "Casey",
    "headline": (
        "Cyber-security senior with deep experience across online "
        "safety and digital-harm prevention. Has prior governance "
        "experience and is looking for a UK trusteeship where his "
        "technical credibility and policy understanding can shape "
        "how a charity protects people from digital harm."
    ),
    "facts": [
        {
            "label": "Looking for",
            "value": (
                "Online safety / digital harm / cyber-security focused "
                "charity — wants the technical side of the mission to "
                "matter, not be a side note"
            ),
        },
        {
            "label": "Lives",
            "value": (
                "London (placeholder — refine via the New Candidate "
                "form when you next see him)"
            ),
        },
        {
            "label": "Brings",
            "value": (
                "Senior cyber-security leadership, governance "
                "experience from previous board involvement, fluent "
                "in technical risk and digital policy"
            ),
        },
        {
            "label": "Note",
            "value": (
                "PLACEHOLDER seed — Casey was originally captured via "
                "the New Candidate form during the cascade A/B "
                "validation work. Re-seeded after a DB reset so the "
                "candidate list works end-to-end; please refresh his "
                "brief via the form when convenient."
            ),
        },
    ],
    "sections": [
        {
            "heading": "Validation context",
            "body": (
                "Casey is the documented validation baseline for the "
                "matcher's quality. His full-Sonnet matches CSV "
                "(outputs/casey_matches_full_sonnet.csv) is the "
                "reference any future cost-optimisation has to beat — "
                "27 evidence rows, with THE CYBER TRUST at score 9 "
                "as the researcher-confirmed top match. Don't drop "
                "him from the seed."
            ),
        },
    ],
    "matches_csv_path": "outputs/casey_matches.csv",
    "advertised_matches_csv_path": "outputs/casey_advertised_matches.csv",
}


def seed_robin(db: Session) -> Optional[Candidate]:
    """Insert-or-update Robin's row. Returns the persisted Candidate,
    or None if Robin has been tombstoned via the do_not_seed table.
    """
    return _upsert(db, ROBIN_BRIEF)


def seed_casey(db: Session) -> Optional[Candidate]:
    """Seed the canonical 'casey' validation candidate. Idempotent.
    Returns None if Casey has been tombstoned.
    """
    return _upsert(db, CASEY_BRIEF)


def seed_all(db: Session) -> list[Candidate]:
    """Seed every brief in this module. The startup hook calls this so
    the live DB always has the canonical candidate set without a
    manual step.

    Tombstoned candidates are skipped — see `_upsert` for the
    mechanism. The returned list contains only candidates that
    actually got persisted, so an admin who hard-deleted Robin
    sees `len(seed_all(...)) == 1` on the next boot, not a
    re-resurrected Robin.
    """
    seeded = [seed_robin(db), seed_casey(db)]
    return [c for c in seeded if c is not None]
