"""
When each recruiter-website role was first seen (3 Dec 2026).

Jane Doe wants to sort All roles by "Newest" to see what came in today.
Scrapers rewrite their CSVs on every refresh (and `scraped_at` is the
refresh time, not when a role appeared), so this keeps a small
first-seen register in outputs/role_first_seen.sqlite:

    key          role URL (or source|title|organisation when there's no URL)
    first_seen   unix time the role first appeared, or 0 for roles that
                 were already listed when tracking began (3 Dec 2026)
    source       scraper script

`record_all()` is called after every refresh and again whenever
All roles loads (cheap: INSERT OR IGNORE), so a role is stamped within
minutes of first being collected. Never raises.
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Iterable, Optional

_ROOT = Path(__file__).resolve().parent.parent.parent.parent
DB_PATH = _ROOT / "outputs" / "role_first_seen.sqlite"


def role_key(source: str, row: dict) -> str:
    url = (row.get("role_url") or "").strip()
    if url:
        return url
    return "|".join((source, (row.get("role_title") or "").strip(), (row.get("charity_name") or "").strip()))


def _connect(path: Path) -> Optional[sqlite3.Connection]:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, timeout=10)
        conn.execute("CREATE TABLE IF NOT EXISTS seen (key TEXT PRIMARY KEY, first_seen REAL NOT NULL, source TEXT)")
        return conn
    except sqlite3.Error:
        return None


def record_all(
    batches: Iterable[tuple[str, list[dict]]],
    *,
    path: Path = DB_PATH,
    now: Optional[float] = None,
) -> int:
    """Stamp roles not seen before, for (source, rows) batches. Returns
    how many were new. When the register is empty (the very first run)
    every role is stamped 0, "listed before tracking began", so they
    don't all look new on day one."""
    conn = _connect(path)
    if conn is None:
        return 0
    try:
        empty = conn.execute("SELECT 1 FROM seen LIMIT 1").fetchone() is None
        stamp = 0.0 if empty else (now or time.time())
        values = [
            (role_key(source, r), stamp, source)
            for source, rows in batches
            for r in rows
            if (r.get("role_title") or "").strip()
        ]
        before = conn.total_changes
        conn.executemany("INSERT OR IGNORE INTO seen (key, first_seen, source) VALUES (?, ?, ?)", values)
        conn.commit()
        return 0 if empty else conn.total_changes - before
    except sqlite3.Error:
        return 0
    finally:
        conn.close()


def lookup(keys: list[str], *, path: Path = DB_PATH) -> dict[str, float]:
    """{key: first_seen} for the keys the register knows."""
    if not keys or not path.exists():
        return {}
    out: dict[str, float] = {}
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            for i in range(0, len(keys), 500):
                chunk = keys[i:i + 500]
                q = "SELECT key, first_seen FROM seen WHERE key IN (%s)" % ",".join("?" * len(chunk))
                out.update(dict(conn.execute(q, chunk).fetchall()))
        finally:
            conn.close()
    except sqlite3.Error:
        return {}
    return out
