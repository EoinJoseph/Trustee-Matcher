"""
Trustee Matcher backend — FastAPI app entrypoint.

Run locally:
    cd backend
    uvicorn app.main:app --reload --port 8000

Deployed on Fly.io as `trustee-matcher-backend`. Behind the Fly proxy
the app listens on 0.0.0.0:8080 — see fly.toml.
"""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import admin as admin_routes
from app.api import auth as auth_routes
from app.api import candidates as candidates_routes
from app.api import feedback as feedback_routes
from app.api import general_feedback as general_feedback_routes
from app.api import matches as matches_routes
from app.api import organisations as organisations_routes
from app.api import shortlist as shortlist_routes
from app.api import sources as sources_routes
from app.core.config import settings
from app.db import get_sessionmaker
from app.db.seed import seed_all

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):  # noqa: ARG001 — fastapi lifespan signature
    """Startup hook.

    1. Seed canonical candidates into the DB. Idempotent — upserts.
       Means a fresh container (or a dropped dev DB) gets a working
       state without an explicit seed step.

    2. Sweep matcher status files for orphaned "in-flight" entries.
       When uvicorn died mid-run (taskkill, OOM, Ctrl+C-leaving-
       orphans on Windows), the status file is left saying "scanning"
       even though no subprocess is alive. The frontend polls it and
       shows a running banner that never resolves. Sweep flips those
       to "stale" so the UI renders correctly. Eoin hit this last
       night when his Ctrl+C left the matcher subprocess orphaned.
    """
    SessionLocal = get_sessionmaker()
    try:
        with SessionLocal() as db:
            seed_all(db)
    except Exception:
        # Don't take the API down if seed fails — log and continue.
        # The brief endpoint will 404 until the DB is fixed, which is
        # a clearer signal than a refused-to-start backend.
        logger.exception("Candidate seed failed at startup.")

    try:
        import sys as _sys
        from pathlib import Path as _Path
        _project_root = _Path(__file__).resolve().parents[2]
        matcher_dir = _project_root / "backend" / "app" / "matcher"
        if str(matcher_dir) not in _sys.path:
            _sys.path.insert(0, str(matcher_dir))
        from stale_status_sweep import sweep_once
        updated = sweep_once(_project_root)
        if updated:
            logger.info(
                "Stale-status sweep marked %d orphaned status file(s).",
                updated,
            )
    except Exception:
        # Don't take the API down if the sweep fails — log and
        # continue. The status endpoint has its own stale-age
        # check as a fallback.
        logger.exception("Stale-status sweep failed at startup.")

    # 3. Kick off CCEW register bootstrap in the background (task #93).
    #    On a fresh production deploy the charity_register table is
    #    empty and the JSON files are no longer baked into the image.
    #    The bootstrap thread downloads CCEW publicextract from the
    #    Charity Commission's blob storage and ingests into Postgres
    #    so the matcher's SQL fast path is available without manual
    #    `fly ssh console` steps.
    #
    #    Idempotent: subsequent boots see the table populated and
    #    return immediately. The unadvertised matcher serialises on
    #    the same lock so it cooperates if a researcher hits Score
    #    mid-bootstrap.
    try:
        from register_bootstrap import start_background_bootstrap
        thread = start_background_bootstrap()
        if thread is not None:
            logger.info(
                "CCEW register bootstrap kicked off in background "
                "(thread=%s). Matcher will use the SQL fast path "
                "once the bootstrap finishes (5-10 min on a fresh "
                "deploy, ~1 sec on a warm boot).",
                thread.name,
            )
    except Exception:
        # Same defensive pattern — bootstrap failure shouldn't keep
        # the API offline. filter_charities falls back to the pandas
        # path (which will then complain about missing JSON, but
        # that's loud enough to surface the issue).
        logger.exception("Register bootstrap failed to start.")

    # 4. Scottish (OSCR) + Northern Ireland (CCNI) registers (3 Nov 2026).
    #    Downloaded on the server instead of baked into the image, so a
    #    fresh clone deploys and the files stay current. Background
    #    thread; ~20 MB; skips if the local copy is under 7 days old.
    #    REGISTER_REFRESH_ENABLED=0 turns it off.
    if os.environ.get("REGISTER_REFRESH_ENABLED", "1").strip() not in {"0", "false", "no", "off"}:
        try:
            from register_refresh import start_background as _start_register_refresh
            _start_register_refresh()
        except Exception:
            logger.exception("OSCR/CCNI register refresh failed to start.")
        # England & Wales (CCEW) in Postgres: refresh when over 30 days
        # old. The empty-table bootstrap above never re-ran, so it sat
        # at 21 May 2026 until this was added.
        try:
            from register_bootstrap import start_background_ccew_refresh
            start_background_ccew_refresh()
        except Exception:
            logger.exception("CCEW monthly refresh failed to start.")

    # 5. Daily automatic source refresh (3 Nov 2026). Same code path as
    #    the "Refresh source data" button, once a day at 05:00 London.
    #    See app/daily_refresh.py. DAILY_REFRESH_ENABLED=0 turns it off.
    try:
        from app.daily_refresh import start as _start_daily_refresh
        _start_daily_refresh()
    except Exception:
        logger.exception("Daily refresh scheduler failed to start.")

    yield

app = FastAPI(
    title="Trustee Matcher",
    description=(
        "Backend for Trustees Unlimited's Step on Board matching tool. "
        "Auth + matcher endpoints, with a Next.js frontend on top."
    ),
    version="1.1.0-dev",
    lifespan=lifespan,
)

# CORS — only the deployed frontend (and localhost during dev) can call us.
# Cookie-based auth means we MUST allow_credentials=True; that requires
# explicit origins, no wildcards.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        settings.app_url,           # deployed frontend
        "http://localhost:3000",    # local Next.js dev
    ],
    allow_credentials=True,
    allow_methods=["GET", "POST", "DELETE", "PUT", "PATCH"],
    allow_headers=["*"],
)

# Routes
app.include_router(auth_routes.router)
app.include_router(candidates_routes.router)
# Sibling router carrying the cross-candidate /api/match-runs/...
# endpoints (e.g. global advertised status). Lives in candidates.py
# because of mutual-import constraints with the wrapper's status
# helpers, but isn't candidate-scoped.
app.include_router(candidates_routes._global_router)
app.include_router(matches_routes.router)
app.include_router(feedback_routes.router)
app.include_router(shortlist_routes.router)
app.include_router(general_feedback_routes.router)
app.include_router(admin_routes.router)
# Sources panel + recommendation submission + admin export.
# Two routers in app.api.sources: researcher-facing
# (/api/sources/..., /api/recommendations) and admin-only
# (/api/admin/recommendations).
app.include_router(organisations_routes.router)
app.include_router(sources_routes.router)
app.include_router(sources_routes.admin_router)


@app.get("/api/health", tags=["meta"])
def health() -> dict:
    """Liveness check used by Fly's healthchecks + during local dev."""
    return {"status": "ok"}


@app.get("/", tags=["meta"])
def root() -> dict:
    """Root response for clarity if someone hits the API URL in a browser."""
    return {
        "service": "trustee-matcher",
        "version": app.version,
        "note": "API only — the user interface is the Next.js frontend.",
    }
