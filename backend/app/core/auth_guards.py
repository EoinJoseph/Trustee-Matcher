"""
Pre-deploy security guards on the auth flow.

Two protections, both flagged in `docs/security.md` "Before any
production deploy" checklist:

1. **One-time magic-link enforcement** — magic-link tokens are
   HMAC-signed with a 15-min TTL. Without replay protection, an
   attacker who finds the email link (intercepted, shared inbox)
   can reuse it within 15 minutes. We record consumed token hashes
   in the `consumed_magic_links` table and refuse re-use.

2. **Rate limiting on /auth/request** — without it, an attacker
   (or a misconfigured frontend retry loop) can spam unlimited
   magic-link emails to a researcher's inbox. We track recent
   requests in-memory per-email + per-IP and silently drop
   anything past the limit.

Both are deliberately conservative — security improvements that
don't change happy-path UX.
"""

from __future__ import annotations

import hashlib
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from typing import Deque

from sqlalchemy.orm import Session

from app.db.models import ConsumedMagicLink

# -----------------------------------------------------------
# One-time magic-link enforcement
# -----------------------------------------------------------

def _hash_token(token: str) -> str:
    """SHA-256 of the raw magic-link token. Stored in the DB instead
    of the token itself so a DB-table leak doesn't hand an attacker
    valid tokens — they'd need a pre-image attack on SHA-256.
    """
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _as_utc(dt: datetime) -> datetime:
    """Normalise a possibly-naive datetime to tz-aware UTC.

    SQLite drops timezone info on round-trip, so a value we wrote
    with `datetime.now(timezone.utc)` comes back naive. Treat naive
    datetimes as if they were already UTC — fine for our use because
    everything we write is UTC.
    """
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def is_token_consumed(db: Session, token: str) -> bool:
    """Has this magic-link token already been redeemed?

    Looks up the SHA-256 hash in `consumed_magic_links`. Returns True
    if found AND not yet past `expires_at` (rows past expiry are
    treated as not-consumed because the underlying token can no
    longer be valid anyway — itsdangerous TTL check will reject it
    cleanly).
    """
    row = db.get(ConsumedMagicLink, _hash_token(token))
    if row is None:
        return False
    # Defensive: if somehow the row stuck around past expiry, don't
    # use it as a replay-block signal — the token-signing layer's
    # own TTL check is authoritative for expiry.
    if _as_utc(row.expires_at) < datetime.now(timezone.utc):
        return False
    return True


def mark_token_consumed(
    db: Session,
    token: str,
    *,
    token_ttl_minutes: int = 15,
) -> None:
    """Record a magic-link token as consumed so subsequent /verify
    calls with the same token can be rejected.

    Idempotent — if the row already exists (rare race condition
    between two concurrent verify calls), do nothing rather than
    crash. Either request wins; the second one's subsequent token
    check will reject it cleanly on the next request anyway.
    """
    token_hash = _hash_token(token)
    existing = db.get(ConsumedMagicLink, token_hash)
    if existing is not None:
        return
    now = datetime.now(timezone.utc)
    row = ConsumedMagicLink(
        token_hash=token_hash,
        consumed_at=now,
        expires_at=now + timedelta(minutes=token_ttl_minutes),
    )
    db.add(row)
    db.commit()


def sweep_expired_consumed_tokens(db: Session) -> int:
    """Drop rows that are past their expiry — the underlying tokens
    couldn't be replayed anyway because itsdangerous would reject
    them on TTL grounds. Cheap maintenance; safe to call from a
    startup hook or a periodic task.

    SQLite-friendly: compares against a naive datetime because SQLite
    stores datetimes naively. Postgres handles tz-aware fine; the
    naive `now` still works because everything in the column was
    written from UTC.
    """
    # Pass a naive UTC datetime so the comparison works uniformly
    # across SQLite (naive) and Postgres (aware).
    now_naive_utc = datetime.utcnow()
    deleted = (
        db.query(ConsumedMagicLink)
        .filter(ConsumedMagicLink.expires_at < now_naive_utc)
        .delete()
    )
    db.commit()
    return deleted


# -----------------------------------------------------------
# Rate limiting on /auth/request
# -----------------------------------------------------------

# In-memory sliding-window counter. Keys can be email addresses or
# IP strings; values are deques of timestamps (oldest first). When
# a new request arrives we drop timestamps outside the window, then
# check the remaining count against the limit.
#
# Single-worker assumption: this state is per-process. With multiple
# uvicorn workers each worker has its own dict. For TU's single-Fly-
# machine v1 deploy that's fine. If we ever scale horizontally,
# replace with Redis. Noted in docs/security.md as known debt.

_rate_lock = threading.Lock()
_email_window: dict[str, Deque[float]] = defaultdict(deque)
_ip_window: dict[str, Deque[float]] = defaultdict(deque)

# Tunables. Read at module load — change requires API restart, fine
# for our scale. Generous enough that a real researcher can't be
# rate-limited by accident; tight enough that an attacker can't spam.
EMAIL_LIMIT_PER_HOUR = 5
IP_LIMIT_PER_HOUR = 30
WINDOW_SECONDS = 3600


def _prune_window(window: Deque[float], now: float) -> None:
    """Drop entries older than the rate-limit window."""
    cutoff = now - WINDOW_SECONDS
    while window and window[0] < cutoff:
        window.popleft()


def record_and_check_request_rate(
    *,
    email: str,
    ip: str | None,
) -> bool:
    """Record this request and report whether the caller is within
    the rate limit.

    Returns True if the request should proceed, False if it should
    be silently dropped (without leaking which limit was hit — the
    /auth/request endpoint already returns 202 regardless, so the
    caller can't tell rate-limited from happy-path).

    Tracks two windows independently:
      - per-email — protects an individual researcher's inbox from
                    being spammed via repeated requests for their
                    address
      - per-IP    — protects against a botnet-style attacker
                    cycling through many email addresses from
                    the same source
    """
    now = time.time()
    email_key = email.lower().strip()
    ip_key = (ip or "unknown").strip()

    with _rate_lock:
        email_q = _email_window[email_key]
        ip_q = _ip_window[ip_key]
        _prune_window(email_q, now)
        _prune_window(ip_q, now)

        if len(email_q) >= EMAIL_LIMIT_PER_HOUR:
            return False
        if len(ip_q) >= IP_LIMIT_PER_HOUR:
            return False

        email_q.append(now)
        ip_q.append(now)
        return True


def _reset_rate_state_for_tests() -> None:
    """Test-only hook to clear the in-memory windows between tests.
    Production code never calls this.
    """
    with _rate_lock:
        _email_window.clear()
        _ip_window.clear()
