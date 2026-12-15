"""
Give every un-owned organisation and candidate an owner (4 Nov 2026).

Per-researcher workspaces added `owner_email`. Rows created before that
have no owner and stay visible to everyone until this script runs.
Eoin chose: everything already in the app belongs to Jane Doe.

    python backend/app/scripts/assign_owner.py --email someone@trustees-unlimited.co.uk
    python backend/app/scripts/assign_owner.py --email someone@trustees-unlimited.co.uk --confirm

Dry run by default. Only touches rows whose owner is empty, so running
it twice is harmless. The built-in "unassigned" organisation is never
given an owner. The email is typed on the server, never stored in code.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_BACKEND = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(_BACKEND))

from app.core.ownership import norm  # noqa: E402
from app.db.models import Candidate, Organisation  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

KEEP_SHARED = "unassigned"


def run(db: Session, email: str, *, confirm: bool) -> dict:
    owner = norm(email)
    orgs = db.query(Organisation).filter(Organisation.owner_email.is_(None), Organisation.id != KEEP_SHARED).all()
    cands = db.query(Candidate).filter(Candidate.owner_email.is_(None)).all()
    summary = {
        "owner": owner,
        "organisations": [o.name for o in orgs],
        "candidates": [c.name for c in cands],
        "confirmed": confirm,
    }
    if confirm:
        for o in orgs:
            o.owner_email = owner
        for c in cands:
            c.owner_email = owner
        db.commit()
    return summary


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--email", required=True, help="the researcher who should own the existing data")
    ap.add_argument("--confirm", action="store_true", help="actually write (otherwise a dry run)")
    args = ap.parse_args(argv)
    if "@" not in args.email:
        print("That doesn't look like an email address.")
        return 2

    from app.db import get_sessionmaker

    with get_sessionmaker()() as db:
        out = run(db, args.email, confirm=args.confirm)

    print(f"Owner: {out['owner']}")
    print(f"  organisations ({len(out['organisations'])}): {', '.join(out['organisations']) or '-'}")
    print(f"  candidates    ({len(out['candidates'])}): {', '.join(out['candidates']) or '-'}")
    if not args.confirm:
        print("\nDRY RUN: nothing changed. Re-run with --confirm to assign.")
    else:
        print("\nAssigned.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
