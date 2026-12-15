"""
Where is the API money going? (4 Nov 2026)

    python backend/app/scripts/cost_report.py            # last 14 days
    python backend/app/scripts/cost_report.py --days 60

Reads outputs/api_cost_log.csv and prints, all including 20% VAT:
  - spend per day
  - today's spend by job type (charity websites, recruiter websites, ...)
  - spend by candidate over the period (with names, when still in the DB)
  - today's spend by hour, to spot a single expensive run

Read-only. Rows logged before 4 Nov have no candidate, so they show as
"(not recorded)" in the per-candidate table.
"""

from __future__ import annotations

import argparse
import csv
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

_BACKEND = Path(__file__).resolve().parent.parent.parent
_ROOT = _BACKEND.parent
sys.path.insert(0, str(_BACKEND))

USD_TO_GBP = 0.79
VAT = 1.20
LOG = _ROOT / "outputs" / "api_cost_log.csv"

JOB_NAMES = {
    "evaluate": "Charity websites (scoring)",
    "triage": "Charity websites (triage)",
    "advertised_evaluate": "Recruiter websites (scoring)",
    "geo_check": "Location second check",
    "ping": "Connection check",
}


def _gbp(usd: float) -> float:
    return usd * USD_TO_GBP * VAT


def _rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def _ts(row: dict):
    try:
        return datetime.fromisoformat((row.get("timestamp") or "").replace("Z", "")).replace(tzinfo=None)
    except ValueError:
        return None


def _cost(row: dict) -> float:
    try:
        return float(row.get("cost_usd") or 0)
    except ValueError:
        return 0.0


def _names() -> dict[str, str]:
    try:
        from app.db import get_sessionmaker
        from app.db.models import Candidate

        with get_sessionmaker()() as db:
            return {c.id: c.name for c in db.query(Candidate.id, Candidate.name)}
    except Exception:  # noqa: BLE001 — report still useful without names
        return {}


def report(rows: list[dict], *, days: int, now: datetime, names: dict[str, str]) -> str:
    start = (now - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    today = now.date()
    by_day: dict = defaultdict(float)
    by_job_today: dict = defaultdict(lambda: [0.0, 0])
    by_cand: dict = defaultdict(float)
    by_hour_today: dict = defaultdict(float)
    for r in rows:
        ts = _ts(r)
        if ts is None or ts < start:
            continue
        c = _cost(r)
        by_day[ts.date()] += c
        by_cand[r.get("candidate_id") or ""] += c
        if ts.date() == today:
            job = JOB_NAMES.get(r.get("operation") or "", r.get("operation") or "other")
            by_job_today[job][0] += c
            by_job_today[job][1] += 1
            by_hour_today[ts.hour] += c

    out = [f"API spend, last {days} days (GBP incl. VAT)", ""]
    out.append("By day")
    total = 0.0
    for i in range(days):
        d = (start + timedelta(days=i)).date()
        v = _gbp(by_day.get(d, 0.0))
        total += v
        out.append(f"  {d:%a %d %b}  £{v:8.2f}  {'#' * min(60, int(v))}")
    out.append(f"  {'Total':<10}  £{total:8.2f}")
    out += ["", "Today by job"]
    for job, (v, n) in sorted(by_job_today.items(), key=lambda kv: -kv[1][0]):
        out.append(f"  {job:<32} £{_gbp(v):8.2f}  ({n} calls)")
    if not by_job_today:
        out.append("  (nothing yet today)")
    out += ["", f"By candidate, last {days} days"]
    for cid, v in sorted(by_cand.items(), key=lambda kv: -kv[1])[:15]:
        label = names.get(cid, cid) if cid else "(not recorded)"
        if cid and cid not in names:
            label += " (deleted)"
        out.append(f"  {label:<32} £{_gbp(v):8.2f}")
    out += ["", "Today by hour"]
    for h in sorted(by_hour_today):
        out.append(f"  {h:02d}:00  £{_gbp(by_hour_today[h]):8.2f}")
    if not by_hour_today:
        out.append("  (nothing yet today)")
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=int, default=14)
    args = ap.parse_args(argv)
    print(report(_rows(LOG), days=args.days, now=datetime.now(), names=_names()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
