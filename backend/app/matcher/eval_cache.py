"""
Per-(candidate, charity, brief, content) evaluation cache for the
unadvertised pipeline.

**v2 rewrite (May 2026).** The original v1 cache was keyed by
`registered_charity_number` only, with a 48-hour TTL. Two latent
problems:

  1. **Cross-candidate cache miss was 100%.** Sonnet's verdict on
     a charity is candidate-specific (the prompt includes the
     candidate brief), but the v1 cache key didn't include the
     candidate. So Casey and Robin each paid full price scoring
     the same charity pool, even though architecturally the cache
     could have shared infrastructure if the key had been right.
  2. **48-hour TTL forced re-pay every 2 days.** With our scale
     (~£12/refresh per candidate), that meant £180/month per
     active candidate even if nothing had changed on any charity
     website.

v2 mirrors the advertised cache (`advertised_eval_cache.py`):

  - **Composite key**: (candidate_id, brief_hash, charity_number,
    content_hash). Brief edits invalidate one candidate's whole
    cache; charity-website edits invalidate one (candidate, charity)
    cell.
  - **Long TTL**: 365 days. Content-based invalidation does the
    real work; the TTL is just a once-a-year forced re-eval in
    case we materially change the prompt or model.

Key flow inside the matcher:

  1. Scan the charity's website (always — needed to compute
     content_hash). Free in money terms.
  2. Hash the scanned text.
  3. Look up cache by the composite key.
  4. **Hit** → skip the Sonnet call, return cached eval.
  5. **Miss** (content changed since last scan, or never seen
     this charity, or new candidate / new brief) → call Sonnet,
     cache the result.

The big behavioural shift from v1: every run always SCANS every
charity. v1 skipped the scan on cache hit because the cache key
was charity-stable; v2 must scan to compute the content hash.
Scan time is the same (~25 min for 1,385 charities); the saving
is on API spend, which is the dominant cost in unadvertised
runs.

Schema versioning:

The new table is named `eval_cache_v2`. Old `eval_cache` rows
are abandoned (data was 48h old at most — small loss). Both
tables can coexist in the same SQLite file; v1 will just go
unused and can be dropped manually with `DELETE FROM eval_cache`
or by deleting `outputs/charity_eval_cache.db`.

Storage choice — SQLite still: same reasons as v1 (atomic
writes, no dependency, easy to inspect).

Cache misses are NOT stored — failed scans retry every run.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from claude_evaluator import EvalResult

DEFAULT_CACHE_PATH = Path("outputs/charity_eval_cache.db")
DEFAULT_TTL_DAYS = 365

# v2 table — see module docstring for the rename rationale.
_TABLE = "eval_cache_v2"

_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS {_TABLE} (
    candidate_id              TEXT NOT NULL,
    brief_hash                TEXT NOT NULL,
    registered_charity_number TEXT NOT NULL,
    content_hash              TEXT NOT NULL,
    charity_url               TEXT NOT NULL,
    cached_at                 TEXT NOT NULL,
    eval_json                 TEXT NOT NULL,
    PRIMARY KEY (candidate_id, brief_hash, registered_charity_number, content_hash)
);
CREATE INDEX IF NOT EXISTS idx_eval_v2_cached_at
    ON {_TABLE}(cached_at);
CREATE INDEX IF NOT EXISTS idx_eval_v2_charity
    ON {_TABLE}(registered_charity_number);
"""


def hash_brief(brief: dict) -> str:
    """Stable SHA-1 of the canonical candidate brief.

    The cache key includes this so a brief edit for one candidate
    invalidates their cache cleanly without nuking everyone else's.

    Delegates to `brief_canonical.hash_brief` so the advertised and
    unadvertised pipelines agree on what counts as "the same brief".
    Without canonicalisation, a save-without-changes (or any
    cosmetic difference like trailing whitespace) would change the
    hash and invalidate every cached score — burning £0.30-£1.50
    per re-run for no semantic reason. See `brief_canonical` for
    the full normalisation contract.
    """
    import hashlib as _hashlib

    from app.matcher.prompt_rules import RUBRIC_VERSION, scoring_model
    from brief_canonical import hash_brief as _shared_hash_brief

    # Mix in the rubric version so a scoring-rule change re-scores
    # cached rows instead of serving old-rubric scores (3 Nov 2026).
    return _hashlib.sha1(
        f"{_shared_hash_brief(brief)}|{RUBRIC_VERSION}|{scoring_model()}".encode("utf-8")
    ).hexdigest()


def hash_content(text: str) -> str:
    """Stable SHA-1 of the scanned website text.

    The cache key component that captures "this charity's website
    has / hasn't changed since we last looked at it". A new vacancy
    appearing on the site → different bytes → different hash →
    cache miss → fresh Sonnet evaluation that picks the new
    vacancy up.

    Hashing the text rather than the URL means we catch:
      - new content appearing (vacancy posted)
      - old content disappearing (vacancy taken down)
      - rewordings ("we are recruiting" → "we have an opening")

    Doesn't catch image-only or JS-rendered content changes since
    those aren't in the scanned text the evaluator sees anyway.
    """
    return hashlib.sha1((text or "").encode("utf-8")).hexdigest()


class EvalCache:
    """SQLite-backed cache of charity-evaluation results.

    v2 — composite-keyed by (candidate, brief, charity, content)
    so two candidates against the same charity pool each get
    correctly-cached separate evaluations, and a brief edit or
    website change invalidates the right cells cleanly.

    Designed for read-heavy workloads (one writer at a time, many
    reads per run). Connection opened lazily, held for the cache
    instance's lifetime, closed via `close()` or context-manager
    exit.

    Stats tracked across the instance lifetime so callers can
    print a hit/miss summary at end of run.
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

        # Task #140 — serialise mutations across worker threads. Reads
        # don't need the lock (SQLite + WAL handles concurrent readers
        # natively) but every `put`, `delete`, and `_conn.commit()`
        # acquires it to prevent torn writes.
        self._lock = threading.Lock()

    # -----------------------------------------------------------
    # Connection management
    # -----------------------------------------------------------

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            # Task #140 — `check_same_thread=False` is required because
            # the unadvertised matcher pipeline runs scans in parallel
            # via ThreadPoolExecutor (#126). Each worker thread reads
            # + writes this cache; without the flag, sqlite3 raises
            # `SQLite objects created in a thread can only be used in
            # that same thread` and silently fails 60-80% of scans.
            # Mutations are still serialised via `self._lock` to
            # prevent torn writes; SQLite handles concurrent readers
            # natively under WAL.
            self._conn = sqlite3.connect(
                self.path, check_same_thread=False,
            )
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(_SCHEMA)
            self._conn.commit()
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def __enter__(self) -> "EvalCache":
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
        registered_charity_number: str,
        content_hash: str,
        now: Optional[datetime] = None,
    ) -> Optional[EvalResult]:
        """Return the cached result, or None on miss / expired.

        `now` is injectable for deterministic tests.
        """
        cur = self.conn.execute(
            f"SELECT cached_at, eval_json FROM {_TABLE} "
            "WHERE candidate_id = ? AND brief_hash = ? "
            "AND registered_charity_number = ? AND content_hash = ?",
            (
                str(candidate_id),
                str(brief_hash),
                str(registered_charity_number),
                str(content_hash),
            ),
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
            self.misses += 1
            return None

        valid_keys = {f for f in EvalResult.__dataclass_fields__}
        clean = {k: v for k, v in data.items() if k in valid_keys}
        self.hits += 1
        return EvalResult(**clean)

    def put(
        self,
        *,
        candidate_id: str,
        brief_hash: str,
        registered_charity_number: str,
        content_hash: str,
        charity_url: str,
        result: EvalResult,
        now: Optional[datetime] = None,
    ) -> None:
        """Upsert a cache entry. Always overwrites — TTL is checked
        on read, so re-running fresh evaluations always wins.
        """
        wall_now = now or datetime.now()
        eval_json = json.dumps(asdict(result))

        # Task #140 — serialise writes across ThreadPoolExecutor
        # workers. Without this, two threads can hit
        # INSERT OR REPLACE + commit at exactly the same time and
        # SQLite throws "database is locked" intermittently.
        with self._lock:
            self.conn.execute(
                f"INSERT OR REPLACE INTO {_TABLE} "
                "(candidate_id, brief_hash, registered_charity_number, "
                " content_hash, charity_url, cached_at, eval_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    str(candidate_id),
                    str(brief_hash),
                    str(registered_charity_number),
                    str(content_hash),
                    str(charity_url),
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
        """Wipe all entries. Returns the number deleted."""
        cur = self.conn.execute(f"SELECT COUNT(*) FROM {_TABLE}")
        n = cur.fetchone()[0]
        self.conn.execute(f"DELETE FROM {_TABLE}")
        self.conn.commit()
        return n

    def size(self) -> int:
        """Total entries in the cache (including any past TTL)."""
        cur = self.conn.execute(f"SELECT COUNT(*) FROM {_TABLE}")
        return cur.fetchone()[0]

    def stats_summary(self) -> str:
        """Printable end-of-run summary."""
        total_lookups = self.hits + self.misses
        hit_rate = (self.hits / total_lookups * 100) if total_lookups else 0
        return (
            f"Cache: {self.hits} hits / {self.misses} misses "
            f"({hit_rate:.1f}% hit rate); "
            f"{self.writes} writes; "
            f"{self.expired_skips} expired skips; "
            f"{self.size()} total entries on disk."
        )
