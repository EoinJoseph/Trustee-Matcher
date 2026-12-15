"""
Per-source refresh health: did the last scrape attempt work, and is
the data we hold for that source still fresh enough to match on?

Why this exists (3 Nov 2026)
----------------------------

Every scraper keeps its previous CSV when a fetch fails or parses 0
roles. That's the right instinct for a one-off blip, but it meant a
source that broke for good kept serving the same roles forever:

- Women on Boards' public board was replaced by Nurole's members-only
  site, yet 131 roles from 1 June were still being matched in November.
- Oxford HR, Campbell Tickell and Green Park all showed "Jun 1" in the
  Sources panel for five months with nothing flagging it.

Two fixes live here:

1. `record_attempt` writes the outcome of every scrape (from refresh-all
   and the per-source Refresh button) to `outputs/source_health.json`,
   so the Sources panel can say *why* a source is stale.
2. `is_stale` lets the matcher skip source CSVs that haven't been
   rewritten for `MAX_SOURCE_AGE_DAYS` (default 14). Old roles from a
   dead source no longer reach Sonnet or the researcher.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent.parent
HEALTH_PATH = _PROJECT_ROOT / "outputs" / "source_health.json"

DEFAULT_MAX_SOURCE_AGE_DAYS = 14


def max_source_age_days() -> int:
    """How old a source CSV may get before the matcher ignores it.

    Override with the MAX_SOURCE_AGE_DAYS env var (0 disables the check).
    """
    raw = os.environ.get("MAX_SOURCE_AGE_DAYS")
    if raw is None:
        return DEFAULT_MAX_SOURCE_AGE_DAYS
    try:
        return max(0, int(raw))
    except ValueError:
        return DEFAULT_MAX_SOURCE_AGE_DAYS


def csv_age_days(path: Path, now: Optional[float] = None) -> Optional[float]:
    """Age of a file in days from its mtime, or None if missing."""
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return None
    return ((now or time.time()) - mtime) / 86400.0


def is_stale(path: Path, now: Optional[float] = None) -> bool:
    """True if the CSV hasn't been rewritten within the age limit."""
    limit = max_source_age_days()
    if limit == 0:
        return False
    age = csv_age_days(path, now)
    return age is not None and age > limit


def _summarise(message: str) -> str:
    """Pick the most useful line from a scraper's output tail."""
    lines = [ln.strip() for ln in (message or "").splitlines() if ln.strip()]
    for ln in reversed(lines):
        if "ERROR" in ln or "HTTP" in ln or "Error" in ln:
            return ln[:300]
    return (lines[-1] if lines else message or "")[:300]


def read_all() -> dict[str, dict]:
    """Return {script: entry}. Empty dict if the file is missing/corrupt."""
    try:
        with HEALTH_PATH.open(encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def record_attempt(script: str, ok: bool, message: str = "", exit_code: Optional[int] = None) -> None:
    """Record one scrape attempt. Never raises: health tracking must
    not be able to break a refresh."""
    try:
        data = read_all()
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        entry = data.get(script, {})
        entry.update(
            {
                "last_attempt_at": now,
                "last_attempt_ok": bool(ok),
                "exit_code": exit_code,
                "last_error": None if ok else _summarise(message),
            }
        )
        if ok:
            entry["last_success_at"] = now
            entry["consecutive_failures"] = 0
        else:
            entry["consecutive_failures"] = int(entry.get("consecutive_failures") or 0) + 1
        data[script] = entry
        HEALTH_PATH.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=HEALTH_PATH.parent, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, sort_keys=True)
        os.replace(tmp, HEALTH_PATH)
    except Exception as exc:  # noqa: BLE001
        print(f"  (source_health: could not record {script}: {exc})")
