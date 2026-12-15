"""
Per-(candidate, advertised-role) evaluation cache.

The cost-control layer for the advertised semantic ranker. Each
Sonnet call costs roughly $0.014 in advertised-pipeline shape
(2.5K input tokens + 400 output × Sonnet pricing). At ~150-400
roles per candidate after hard filters, that's £3-£5 of API
spend per first-pass per candidate. Without caching, every
re-run pays that cost again.

What this DOES save:
- Same candidate, same role, no source-side edit: cache hit, £0.
- Daily refresh discovers 5-10 new roles: pay only for those.
- Researcher tunes the brief: full re-pass for THAT candidate
  only (cache key includes brief_hash).
- A second candidate joining doesn't share scoring with the
  first — semantic scoring is candidate-specific by definition,
  so cache miss rate is 100% across candidates.

What this does NOT save (and shouldn't):
- A meaningful change to the brief (cause edit, geography
  expansion, headline rewrite) correctly invalidates everything
  for that candidate. Score consistency wins over saved pennies.
- A role description edit at the source (rare but happens)
  correctly invalidates that single role. Same logic.

Cache key composition:
    candidate_id      — slug from the candidates table.
    brief_hash        — SHA-1 of the brief content used in the
                        prompt. Edit-the-brief = cache miss.
    role_url          — stable identity for the role.
    role_content_hash — SHA-1 of role title + description.
                        Edit-at-source = cache miss for that role.

Storage: SQLite (same choice as `eval_cache.py` for the same
reasons — atomic writes, no dependencies, easy to inspect).

TTL: 365 days. Originally set to 30 days as a belt-and-braces
"forced re-eval after a month" safety net, but we already have
robust content-based invalidation (`brief_hash` catches brief
edits, `role_content_hash` catches role-text edits at source),
so a short TTL just makes us re-pay every month on entries that
haven't actually changed. At 50 candidates that's ~£150/month
of pure-TTL spend with nothing different to score against.

A 365-day TTL keeps a yearly forced re-eval (in case we've
shipped a substantively-different prompt or moved models) but
otherwise relies on content invalidation. Saves roughly
£1,500/year for TU's projected scale with no quality cost.

If we ever want strictly "until content changes", set the TTL
to a huge number (e.g. 10 years). The cache file size stays
trivial either way — ~700 roles × ~50 candidates = ~35K rows
of SQLite, which is rounding-error storage.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from advertised_evaluator import AdvertisedEvalResult

DEFAULT_CACHE_PATH = Path("outputs/advertised_eval_cache.db")
# 365 days — see the TTL discussion in the module docstring.
# Content-based invalidation (brief_hash + role_content_hash) is
# the real safety net; the TTL is just a once-a-year forced
# re-eval in case we've materially changed the prompt or model.
DEFAULT_TTL_DAYS = 365

_SCHEMA = """
CREATE TABLE IF NOT EXISTS advertised_eval_cache (
    candidate_id      TEXT NOT NULL,
    brief_hash        TEXT NOT NULL,
    role_url          TEXT NOT NULL,
    role_content_hash TEXT NOT NULL,
    cached_at         TEXT NOT NULL,
    eval_json         TEXT NOT NULL,
    PRIMARY KEY (candidate_id, brief_hash, role_url, role_content_hash)
);
CREATE INDEX IF NOT EXISTS idx_advertised_cached_at
    ON advertised_eval_cache(cached_at);
CREATE INDEX IF NOT EXISTS idx_advertised_role_url
    ON advertised_eval_cache(role_url);
"""


def hash_brief(candidate_brief: dict) -> str:
    """Stable SHA-1 of the canonical candidate brief.

    Delegates to `brief_canonical.hash_brief` so the advertised and
    unadvertised pipelines agree on what counts as "the same brief".
    The canonicaliser strips whitespace, drops metadata fields
    (`id`, `updated_at`, etc), sorts string lists, and treats
    empty/missing values as equivalent — so a researcher pressing
    Save on the edit form without making material changes no longer
    invalidates every cached score. See `brief_canonical` for the
    full contract.
    """
    import hashlib as _hashlib

    from app.matcher.prompt_rules import RUBRIC_VERSION, scoring_model
    from brief_canonical import hash_brief as _shared_hash_brief

    # Mix in the rubric version so a scoring-rule change re-scores
    # cached rows instead of serving old-rubric scores (3 Nov 2026).
    return _hashlib.sha1(
        f"{_shared_hash_brief(candidate_brief)}|{RUBRIC_VERSION}|{scoring_model()}".encode("utf-8")
    ).hexdigest()


def hash_role_content(role: dict) -> str:
    """Stable SHA-1 of the role-content fields the evaluator
    actually feeds to Claude. Specifically the role title and
    description — those are the fields that, if edited at the
    source, change the answer Claude would give.

    Other fields (closing_date, time_commitment, salary, source)
    are passed to Claude but don't change the substantive fit
    judgement; including them in the hash would invalidate the
    cache when a role gets re-scraped with an updated time-commitment
    string but otherwise unchanged content.
    """
    payload = json.dumps(
        {
            "title": role.get("role_title") or "",
            "charity": role.get("charity_name") or "",
            "description": role.get("description") or "",
            "location": role.get("location") or "",
        },
        sort_keys=True,
    )
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


class AdvertisedEvalCache:
    """SQLite-backed cache of advertised-role evaluation results.

    Designed for read-heavy workloads (one writer per matcher run,
    many reads as the matcher loops through roles). Connection
    opened lazily, held for the cache instance's lifetime, closed
    via `close()` or context-manager exit.

    Stats are tallied across the lifetime of the instance so
    callers can print a hit/miss summary at end of run — same
    pattern as `eval_cache.py`.
    """

    def __init__(
        self,
        path: Path = DEFAULT_CACHE_PATH,
        *,
        ttl_days: float = DEFAULT_TTL_DAYS,
    ) -> None:
        self.path = path
        self.ttl = timedelta(days=ttl_days)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn: Optional[sqlite3.Connection] = None

        self.hits = 0
        self.misses = 0
        self.writes = 0
        self.expired_skips = 0

    # -----------------------------------------------------------
    # Connection management
    # -----------------------------------------------------------

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = sqlite3.connect(self.path)
            self._conn.executescript(_SCHEMA)
            self._conn.commit()
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def __enter__(self) -> "AdvertisedEvalCache":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -----------------------------------------------------------
    # Read / write
    # -----------------------------------------------------------

    def get(
        self,
        *,
        candidate_id: str,
        brief_hash: str,
        role_url: str,
        role_content_hash: str,
        now: Optional[datetime] = None,
    ) -> Optional[AdvertisedEvalResult]:
        """Return the cached result, or None on miss / expired.

        `now` is injectable for deterministic tests.
        """
        cur = self.conn.execute(
            "SELECT cached_at, eval_json FROM advertised_eval_cache "
            "WHERE candidate_id = ? AND brief_hash = ? "
            "AND role_url = ? AND role_content_hash = ?",
            (candidate_id, brief_hash, role_url, role_content_hash),
        )
        row = cur.fetchone()
        if row is None:
            self.misses += 1
            return None

        cached_at = datetime.fromisoformat(row[0])
        wall_now = now or datetime.now()
        if wall_now - cached_at > self.ttl:
            self.expired_skips += 1
            self.misses += 1
            return None

        try:
            data = json.loads(row[1])
        except json.JSONDecodeError:
            # Corrupt row — count as miss, leave in place for next put().
            self.misses += 1
            return None

        # Reconstruct dataclass from the JSON dict. Unknown keys
        # are tolerated (forward-compat with future fields).
        valid_keys = {f for f in AdvertisedEvalResult.__dataclass_fields__}
        clean = {k: v for k, v in data.items() if k in valid_keys}
        self.hits += 1
        return AdvertisedEvalResult(**clean)

    def put(
        self,
        *,
        candidate_id: str,
        brief_hash: str,
        role_url: str,
        role_content_hash: str,
        result: AdvertisedEvalResult,
        now: Optional[datetime] = None,
    ) -> None:
        """Upsert a cache entry. Always overwrites — TTL is checked
        on read, so re-running fresh evaluations always wins.
        """
        wall_now = now or datetime.now()
        eval_json = json.dumps(asdict(result))

        self.conn.execute(
            "INSERT OR REPLACE INTO advertised_eval_cache "
            "(candidate_id, brief_hash, role_url, role_content_hash, "
            " cached_at, eval_json) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                candidate_id,
                brief_hash,
                role_url,
                role_content_hash,
                wall_now.isoformat(timespec="seconds"),
                eval_json,
            ),
        )
        self.conn.commit()
        self.writes += 1

    # -----------------------------------------------------------
    # Maintenance
    # -----------------------------------------------------------

    def clear(self) -> int:
        """Wipe all entries. Returns the number deleted.

        Used by tests and the rare "researcher edited every brief
        and we want a clean slate" reset path.
        """
        cur = self.conn.execute("SELECT COUNT(*) FROM advertised_eval_cache")
        n = cur.fetchone()[0]
        self.conn.execute("DELETE FROM advertised_eval_cache")
        self.conn.commit()
        return n

    def size(self) -> int:
        """Total entries in the cache (including any past TTL)."""
        cur = self.conn.execute("SELECT COUNT(*) FROM advertised_eval_cache")
        return cur.fetchone()[0]

    def stats_summary(self) -> str:
        """Printable end-of-run summary for the matcher CLI."""
        total_lookups = self.hits + self.misses
        hit_rate = (self.hits / total_lookups * 100) if total_lookups else 0
        return (
            f"Advertised cache: {self.hits} hits / {self.misses} misses "
            f"({hit_rate:.1f}% hit rate); "
            f"{self.writes} writes; "
            f"{self.expired_skips} expired skips; "
            f"{self.size()} total entries on disk."
        )
