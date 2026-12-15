"""
Daily automatic "Refresh source data".

Why (3 Nov 2026)
----------------

Until now the only way sources got refreshed was a researcher clicking
"Refresh source data". Nothing ran on a schedule, so on days nobody
clicked, every source silently went a day older. Researcher feedback:
"some aren't auto-updating every day".

How
---

A daemon thread started from the FastAPI lifespan hook. Once a day at
DAILY_REFRESH_HOUR (default 05:00 Europe/London) it calls the same
code path as the button, `trigger_advertised_refresh_all`: scrape every
source, then re-score every active candidate. Eval caching means
unchanged roles cost nothing to re-score; only genuinely new roles
spend Sonnet tokens.

Guards:
- Skips if a refresh finished successfully in the last 20 hours (a
  researcher already clicked the button that morning).
- A refresh already in flight returns 409 from the trigger; we log
  and wait for tomorrow.
- The backend runs one uvicorn process on one always-on machine, so
  there is exactly one scheduler. If that ever changes (more machines
  or --workers), move this to a Fly scheduled machine instead.

Settings (env vars):
- DAILY_REFRESH_ENABLED: "0" turns it off. Default on.
- DAILY_REFRESH_HOUR: 0-23, London time. Default 5.
"""

from __future__ import annotations

import logging
import os
import threading
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

_LONDON = ZoneInfo("Europe/London")
_SKIP_IF_REFRESHED_WITHIN = timedelta(hours=20)
_started = False
_lock = threading.Lock()


def _enabled() -> bool:
    return os.environ.get("DAILY_REFRESH_ENABLED", "1").strip() not in {"0", "false", "no", "off"}


def _hour() -> int:
    try:
        return min(23, max(0, int(os.environ.get("DAILY_REFRESH_HOUR", "5"))))
    except ValueError:
        return 5


def next_run_after(now: datetime, hour: int) -> datetime:
    """Next HH:00 London time strictly after `now` (any tz-aware dt)."""
    local = now.astimezone(_LONDON)
    target = local.replace(hour=hour, minute=0, second=0, microsecond=0)
    if target <= local:
        # Add a day in local time so the hour stays right across BST changes.
        target = (target + timedelta(days=1)).replace(hour=hour)
    return target


def _recently_refreshed(now: datetime) -> bool:
    from app.matcher.advertised_run_status import read_global_status

    last = (read_global_status() or {}).get("last_successful_completed_at")
    if not last:
        return False
    try:
        ts = datetime.fromisoformat(last)
    except (TypeError, ValueError):
        return False
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return now - ts < _SKIP_IF_REFRESHED_WITHIN


def run_once() -> str:
    """Trigger one refresh-all now. Returns a short outcome string."""
    from fastapi import HTTPException

    from app.api.candidates import trigger_advertised_refresh_all

    now = datetime.now(timezone.utc)
    # Keep the Scottish + NI registers current too (weekly; no-op when
    # the local copy is under 7 days old). Never raises.
    try:
        from register_refresh import ensure_fresh

        ensure_fresh()
    except Exception:  # noqa: BLE001
        logger.exception("Register refresh during daily run failed")
    # England & Wales register: monthly (no-op when under 30 days old).
    try:
        from register_bootstrap import refresh_ccew_if_stale

        logger.info("Daily refresh: %s", refresh_ccew_if_stale())
    except Exception:  # noqa: BLE001
        logger.exception("CCEW refresh during daily run failed")
    # Auto-archive candidates nobody has opened for 14 days (27 Nov 2026).
    archived: list[str] = []
    try:
        from app.core.activity import auto_archive_idle
        from app.db import get_sessionmaker

        with get_sessionmaker()() as db:
            archived = auto_archive_idle(db)
        if archived:
            logger.info("Daily refresh: auto-archived (inactive): %s", ", ".join(archived))
    except Exception:  # noqa: BLE001
        logger.exception("Auto-archive during daily run failed")
    if _recently_refreshed(now):
        return "skipped: refreshed within the last 20 hours"
    try:
        trigger_advertised_refresh_all(user="daily-refresh")
    except HTTPException as exc:
        return f"skipped: HTTP {exc.status_code} ({exc.detail})"
    return "started"


def _loop(stop: threading.Event) -> None:
    while not stop.is_set():
        hour = _hour()
        now = datetime.now(timezone.utc)
        target = next_run_after(now, hour)
        wait = (target - now.astimezone(_LONDON)).total_seconds()
        logger.info("Daily refresh: next run %s (in %.0f min)", target.isoformat(), wait / 60)
        if stop.wait(timeout=max(1.0, wait)):
            return
        try:
            outcome = run_once()
            logger.info("Daily refresh: %s", outcome)
        except Exception:  # noqa: BLE001 — never kill the thread
            logger.exception("Daily refresh failed")


def start() -> threading.Event | None:
    """Start the scheduler thread once per process. Returns its stop event."""
    global _started
    if not _enabled():
        logger.info("Daily refresh disabled (DAILY_REFRESH_ENABLED=0)")
        return None
    with _lock:
        if _started:
            return None
        _started = True
    stop = threading.Event()
    threading.Thread(target=_loop, args=(stop,), name="daily-refresh", daemon=True).start()
    return stop
