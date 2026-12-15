"""
Sources + recommendations API routes.

Two distinct things share this router:

1. `GET /api/sources/advertised` — returns the list of currently-
   wired advertised scrapers, with per-source role count and
   last-refreshed timestamp. Used by the frontend's Sources panel
   so researchers can see exactly what the matcher is pulling from
   without reading the codebase.

2. `POST /api/recommendations` and the admin export — a feedback
   channel for researchers to suggest new sources or report gaps
   in pipeline quality. Powers the 4-weeks-after-deploy iteration
   loop. See `app.db.models.SourceRecommendation` for the schema.
"""

from __future__ import annotations

import csv
import io
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.deps import current_admin, current_user
from app.db import get_db
from app.db.models import SourceRecommendation

router = APIRouter(prefix="/api", tags=["sources"])


# -----------------------------------------------------------
# GET /api/sources/advertised — list registered scrapers
# -----------------------------------------------------------


class AdvertisedSource(BaseModel):
    """One row in the Sources panel."""

    name: str
    script: str
    csv_path: str
    role_count: int
    last_refreshed_at: Optional[str] = None  # ISO timestamp or None
    # Health of the most recent scrape attempt (refresh-all or the
    # per-source button). Added 3 Nov 2026 — before this a broken
    # source just showed an old date with no reason.
    last_attempt_at: Optional[str] = None
    last_attempt_ok: Optional[bool] = None
    last_error: Optional[str] = None
    consecutive_failures: int = 0
    # True when the CSV is older than MAX_SOURCE_AGE_DAYS. The matcher
    # ignores stale CSVs, so these roles are NOT reaching candidates.
    is_stale: bool = False


# Path anchor — same pattern as the scraper status modules. Anchors
# to project root so the API works whether uvicorn was launched
# from `backend/` or from the project root.
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent.parent
_OUTPUTS_DIR = _PROJECT_ROOT / "outputs"


def _csv_role_count_and_timestamp(csv_filename: str) -> tuple[int, Optional[str]]:
    """Read a `*_trustee_roles.csv` and return (role_count,
    most_recent_scraped_at). Returns (0, None) if the file is
    missing or empty.

    Reading two values from one disk read keeps the Sources panel
    snappy even with 30 sources — each CSV is small (a few KB to
    a few hundred KB) so this is sub-millisecond per file.
    """
    path = _OUTPUTS_DIR / csv_filename
    if not path.exists():
        return 0, None
    try:
        with path.open(encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
    except (OSError, csv.Error):
        return 0, None
    if not rows:
        return 0, None
    # All rows in one CSV share the same scraped_at (the scraper
    # writes one batch per run). Read the first row.
    return len(rows), rows[0].get("scraped_at") or None


@router.get("/sources/advertised", response_model=list[AdvertisedSource])
def list_advertised_sources(
    _user: dict = Depends(current_user),
) -> list[AdvertisedSource]:
    """Return the orchestrator's `_SCRAPERS` list, enriched with
    per-source CSV stats. Used by the frontend's Sources panel.

    Reads scraper metadata directly from the orchestrator module so
    this endpoint can never drift from what's actually being run.
    Adding a scraper to `_SCRAPERS` automatically surfaces it here.
    """
    # Lazy import — the matcher module's imports (advertised_run_status,
    # scraper-specific modules) are heavy and we don't want to pay
    # for them at API startup, only on the first call.
    import sys
    matcher_dir = _PROJECT_ROOT / "backend" / "app" / "matcher"
    if str(matcher_dir) not in sys.path:
        sys.path.insert(0, str(matcher_dir))
    from refresh_advertised_sources import _SCRAPERS  # type: ignore[import-not-found]
    from source_health import is_stale as _is_stale  # type: ignore[import-not-found]
    from source_health import read_all as _read_health  # type: ignore[import-not-found]

    health = _read_health()
    out: list[AdvertisedSource] = []
    for display_name, script in _SCRAPERS:
        # Convention: scrapers write to outputs/<stem>_trustee_roles.csv
        # where <stem> matches the scraper filename's stem minus
        # `_scraper`. We derive both possible CSV names and pick
        # the one that exists, so renames don't silently break the
        # panel. Most scrapers follow the simple stem→csv mapping,
        # a few use a custom CSV name (charityjob_trustee_roles
        # from charityjob_scraper.py, etc.) — the heuristic covers
        # the common case and the per-scraper override list below
        # patches the rest.
        stem = script.removesuffix("_scraper.py").removesuffix(".py")
        csv_name = _CSV_NAME_OVERRIDES.get(script, f"{stem}_trustee_roles.csv")
        role_count, last_refreshed = _csv_role_count_and_timestamp(csv_name)
        out.append(
            AdvertisedSource(
                name=display_name,
                script=script,
                csv_path=f"outputs/{csv_name}",
                role_count=role_count,
                last_refreshed_at=last_refreshed,
                last_attempt_at=health.get(script, {}).get("last_attempt_at"),
                last_attempt_ok=health.get(script, {}).get("last_attempt_ok"),
                last_error=health.get(script, {}).get("last_error"),
                consecutive_failures=int(
                    health.get(script, {}).get("consecutive_failures") or 0
                ),
                is_stale=_is_stale(_OUTPUTS_DIR / csv_name),
            )
        )
    return out


# Per-scraper CSV name overrides for scrapers whose filename stem
# doesn't match their CSV stem. Add a row here when a scraper writes
# to a non-default CSV filename.
_CSV_NAME_OVERRIDES: dict[str, str] = {
    # Trustees Unlimited writes to trustees_unlimited_trustee_roles.csv
    # (matches the convention — no override needed). Listed here as
    # an explicit empty for future maintainers' clarity:
    # "trustees_unlimited_scraper.py": "trustees_unlimited_trustee_roles.csv",
}


# -----------------------------------------------------------
# GET /api/sources/advertised/statuses — operational status
# -----------------------------------------------------------


class SourceStatus(BaseModel):
    """One operational-status entry for a source.

    Returned for sources flagged as `blocked` / `deprecated` /
    `investigating` in `app.matcher.source_status.SOURCE_STATUS`.
    Active sources don't have an entry — the frontend treats absence
    as "active".
    """

    status: str  # "blocked" | "deprecated" | "investigating"
    reason: str
    # Display name for sources that have been retired from `_SCRAPERS`
    # entirely. None for sources still in the orchestrator — the
    # frontend already has their display name from the
    # /api/sources/advertised endpoint.
    name: Optional[str] = None


@router.get(
    "/sources/advertised/statuses",
    response_model=dict[str, SourceStatus],
)
def list_advertised_source_statuses(
    _user: dict = Depends(current_user),
) -> dict[str, SourceStatus]:
    """Return per-source operational status for non-active sources.

    Used by the Sources panel's "Not working" tab. Sources without a
    non-active status entry are absent from the response — the
    frontend defaults to "active" for any source it sees in the main
    /api/sources/advertised list but not in this map.

    Includes display names for `deprecated` sources that aren't in
    `_SCRAPERS` anymore (so the panel can render their cards on the
    Not-working tab without a separate name lookup).
    """
    from app.matcher.source_status import (
        DEPRECATED_DISPLAY_NAMES,
        effective_status,
    )
    out: dict[str, SourceStatus] = {}
    for script, entry in effective_status().items():
        out[script] = SourceStatus(
            status=entry["status"],
            reason=entry["reason"],
            name=DEPRECATED_DISPLAY_NAMES.get(script),
        )
    return out


# -----------------------------------------------------------
# POST /api/sources/advertised/{source_key}/refresh — single scraper
# -----------------------------------------------------------


class SingleSourceRefreshResult(BaseModel):
    """Response after a per-source refresh."""

    source_key: str
    name: str
    role_count: int
    last_refreshed_at: Optional[str] = None
    duration_seconds: float


# Per-scraper subprocess timeout. Most scrapers finish in a few
# seconds; Reach is the outlier at ~150s. Match the orchestrator's
# ceiling (`_PER_SCRAPER_TIMEOUT_SEC = 300` in
# refresh_advertised_sources.py) so a per-source refresh never times
# out before the orchestrator would.
_SINGLE_SCRAPER_TIMEOUT_SEC = 300


def _record(script: str, ok: bool, message: str, exit_code: Optional[int] = None) -> None:
    """Write one per-source refresh outcome to source_health.json."""
    from source_health import record_attempt  # type: ignore[import-not-found]

    record_attempt(script, ok, message, exit_code)


@router.post(
    "/sources/advertised/{source_key}/refresh",
    response_model=SingleSourceRefreshResult,
)
def refresh_single_advertised_source(
    source_key: str,
    _user: dict = Depends(current_user),
) -> SingleSourceRefreshResult:
    """Refresh one advertised source synchronously.

    Runs a single scraper's __main__ and returns the updated count +
    timestamp. Used by the per-source Refresh button on the Sources
    panel (task #173) — a researcher who notices one source looks
    stale can poke it without paying for a full refresh-all.

    Returns:
        200 — scraper ran, response carries new count + timestamp.
        404 — source_key not in `_SCRAPERS`.
        409 — global refresh-all is in flight; per-source refresh
              would race the orchestrator over the same CSV.
        500 — scraper crashed / timed out / non-zero exit.

    Synchronous on purpose. Most scrapers finish in <5s; Reach is the
    outlier at ~150s. The frontend disables the button + spins
    while the request is in flight, so synchronous is the simpler UX
    contract (no extra polling layer). Wall-clock matches what the
    same scraper takes inside refresh-all.
    """
    import sys
    import time as _time

    # Lazy import — same rationale as list_advertised_sources above.
    matcher_dir = _PROJECT_ROOT / "backend" / "app" / "matcher"
    if str(matcher_dir) not in sys.path:
        sys.path.insert(0, str(matcher_dir))
    from refresh_advertised_sources import _SCRAPERS  # type: ignore[import-not-found]

    # Resolve display name. 404 if unknown.
    display_name: Optional[str] = None
    for name, script in _SCRAPERS:
        if script == source_key:
            display_name = name
            break
    if display_name is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown source_key: {source_key!r}",
        )

    # In-flight guard: if a global refresh-all is running, a per-source
    # refresh would race the orchestrator over the same CSV (last
    # writer wins, but the researcher's per-source result might be
    # silently clobbered by the orchestrator finishing this scraper
    # 2 seconds later). Force a clean error rather than the confusing
    # racey outcome.
    from app.matcher.advertised_run_status import read_global_status
    global_status = read_global_status() or {}
    if global_status.get("status") in {"queued", "refreshing", "matching"}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "A global refresh-all is in flight. Wait for it to finish "
                "(or cancel it from the banner) before refreshing a single "
                "source."
            ),
        )

    script_path = matcher_dir / source_key
    if not script_path.exists():
        # _SCRAPERS knows about it but the file's missing — treat as
        # a 500, not a 404: the catalogue and the disk disagree, that's
        # a server-side problem.
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Scraper script missing on disk: {script_path}",
        )

    started = _time.time()
    try:
        result = subprocess.run(  # noqa: S603 — input bounded to _SCRAPERS
            [sys.executable, str(script_path)],
            cwd=str(_PROJECT_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_SINGLE_SCRAPER_TIMEOUT_SEC,
        )
    except subprocess.TimeoutExpired as e:
        _record(source_key, False, f"timed out after {_SINGLE_SCRAPER_TIMEOUT_SEC}s")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                f"Scraper timed out after {_SINGLE_SCRAPER_TIMEOUT_SEC}s. "
                f"Site may be slow or blocking us."
            ),
        ) from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to run scraper: {type(e).__name__}: {e}",
        ) from e

    duration = _time.time() - started

    if result.returncode != 0:
        # Truncate stderr to keep the response payload bounded.
        tail = (result.stderr or result.stdout or "").strip()[-800:]
        _record(source_key, False, tail, result.returncode)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                f"Scraper exited with code {result.returncode}. "
                f"Last 800 chars of stderr:\n{tail}"
            ),
        )

    _record(source_key, True, "ok", 0)

    # Read the fresh count + timestamp from the CSV the scraper just
    # wrote.
    stem = source_key.removesuffix("_scraper.py").removesuffix(".py")
    csv_name = _CSV_NAME_OVERRIDES.get(source_key, f"{stem}_trustee_roles.csv")
    role_count, last_refreshed = _csv_role_count_and_timestamp(csv_name)

    return SingleSourceRefreshResult(
        source_key=source_key,
        name=display_name,
        role_count=role_count,
        last_refreshed_at=last_refreshed,
        duration_seconds=round(duration, 2),
    )


# -----------------------------------------------------------
# POST /api/recommendations — researcher submits a recommendation
# -----------------------------------------------------------


# Allowed pipeline_type values. Enum-shaped but stored as plain
# string for migration simplicity; we validate here at the boundary.
_ALLOWED_PIPELINE_TYPES = {"advertised", "unadvertised"}


class RecommendationCreate(BaseModel):
    """Body for POST /api/recommendations.

    Either both (source_name, source_url) are populated — a concrete
    source suggestion — or both blank — general pipeline feedback.
    The `comment` field is always required; it's where the actual
    signal lives.
    """

    pipeline_type: str = Field(
        min_length=1,
        description='Either "advertised" or "unadvertised".',
    )
    source_name: Optional[str] = Field(
        default=None,
        max_length=200,
        description=(
            "Optional. Name of the source being suggested (e.g. "
            '"Goodman Masson"). Blank for general feedback.'
        ),
    )
    source_url: Optional[str] = Field(
        default=None,
        max_length=500,
        description=(
            "Optional. URL of the suggested source's live-roles "
            "page. Blank for general feedback."
        ),
    )
    comment: str = Field(
        min_length=1,
        max_length=5000,
        description=(
            "The free-text recommendation / feedback. Required."
        ),
    )


class RecommendationOut(BaseModel):
    """Response after a successful submission."""

    id: int
    created_at: datetime


@router.post(
    "/recommendations",
    response_model=RecommendationOut,
    status_code=status.HTTP_201_CREATED,
)
def submit_recommendation(
    body: RecommendationCreate,
    user: dict = Depends(current_user),
    db: Session = Depends(get_db),
) -> RecommendationOut:
    """Save a researcher's source recommendation / feedback.

    The researcher's email is taken from the auth context — clients
    can't spoof attribution. `created_at` is server-side too.
    """
    if body.pipeline_type not in _ALLOWED_PIPELINE_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"pipeline_type must be one of "
                f"{sorted(_ALLOWED_PIPELINE_TYPES)}; got "
                f"{body.pipeline_type!r}"
            ),
        )

    # Normalise empty strings to None — the form may send
    # "" rather than null from the UI side.
    source_name = (body.source_name or "").strip() or None
    source_url = (body.source_url or "").strip() or None
    comment = body.comment.strip()

    if not comment:
        # Pydantic min_length=1 catches all-whitespace already but
        # defence in depth.
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="comment must not be empty.",
        )

    row = SourceRecommendation(
        user_email=user["email"],
        pipeline_type=body.pipeline_type,
        source_name=source_name,
        source_url=source_url,
        comment=comment,
    )
    db.add(row)
    db.commit()
    db.refresh(row)

    return RecommendationOut(id=row.id, created_at=row.created_at)


# -----------------------------------------------------------
# GET /api/admin/recommendations — admin export
# -----------------------------------------------------------


class RecommendationExportRow(BaseModel):
    """One row in the admin export."""

    id: int
    user_email: str
    pipeline_type: str
    source_name: Optional[str]
    source_url: Optional[str]
    comment: str
    created_at: datetime


_ADMIN_CSV_FIELDS = [
    "id",
    "created_at",
    "user_email",
    "pipeline_type",
    "source_name",
    "source_url",
    "comment",
]


# Defined as a separate router so it gets the /api/admin/ prefix
# (matches the existing admin.py pattern of grouping admin-only
# endpoints under /api/admin/<resource>).
admin_router = APIRouter(prefix="/api/admin", tags=["admin"])


@admin_router.get("/recommendations")
def export_recommendations(
    format: str = Query("json", pattern="^(json|csv)$"),
    _admin: dict = Depends(current_admin),
    db: Session = Depends(get_db),
):
    """Export all source recommendations.

    Default returns JSON; pass `?format=csv` for a downloadable
    spreadsheet. Sorted newest-first so the most recent feedback is
    at the top.
    """
    rows = (
        db.query(SourceRecommendation)
        .order_by(SourceRecommendation.created_at.desc())
        .all()
    )

    if format == "csv":
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=_ADMIN_CSV_FIELDS)
        writer.writeheader()
        for r in rows:
            writer.writerow({
                "id": r.id,
                "created_at": r.created_at.isoformat() if r.created_at else "",
                "user_email": r.user_email,
                "pipeline_type": r.pipeline_type,
                "source_name": r.source_name or "",
                "source_url": r.source_url or "",
                "comment": r.comment,
            })
        buf.seek(0)
        filename = f"source_recommendations_{datetime.utcnow():%Y%m%d}.csv"
        return StreamingResponse(
            iter([buf.getvalue()]),
            media_type="text/csv",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
            },
        )

    return [
        RecommendationExportRow(
            id=r.id,
            user_email=r.user_email,
            pipeline_type=r.pipeline_type,
            source_name=r.source_name,
            source_url=r.source_url,
            comment=r.comment,
            created_at=r.created_at,
        )
        for r in rows
    ]


# -----------------------------------------------------------
# GET /api/roles — browse every collected role (11 Nov 2026)
# -----------------------------------------------------------
# Jane Doe asked to see all the roles each recruiter website has, not
# only the ones matched to a candidate. Reads the same per-source CSVs
# the matcher reads. Roles are public adverts, so every signed-in
# researcher sees the same list.


class BrowseRole(BaseModel):
    source_key: str
    source_name: str
    role_title: str
    charity_name: Optional[str] = None
    location: Optional[str] = None
    closing_date: Optional[str] = None
    time_commitment: Optional[str] = None
    role_url: Optional[str] = None
    summary: Optional[str] = None
    # Filter tags (1 Dec 2026, matcher/role_tags.py).
    salary: Optional[str] = None
    role_type: Optional[str] = None
    causes: list[str] = []
    skills: list[str] = []
    regions: list[str] = []
    pay: Optional[str] = None
    # When the role first appeared (ISO, UTC); None = listed before
    # tracking began on 3 Dec 2026 (matcher/role_first_seen.py).
    first_seen: Optional[str] = None
    # Map point (11 Dec 2026, matcher/role_places.py). None = remote,
    # UK-wide or a location we couldn't place. precision: "town" or "area".
    place: Optional[str] = None
    lat: Optional[float] = None
    lng: Optional[float] = None
    place_precision: Optional[str] = None


class BrowseSource(BaseModel):
    source_key: str
    source_name: str
    count: int
    is_stale: bool = False


class BrowseResponse(BaseModel):
    sources: list[BrowseSource]
    roles: list[BrowseRole]
    total: int


def _advert_texts(urls: list[str]) -> dict[str, str]:
    """Full advert text the matcher has already read, by role URL
    (outputs/advert_text_cache.sqlite, written by advert_reader)."""
    import json
    import sqlite3

    path = _OUTPUTS_DIR / "advert_text_cache.sqlite"
    if not urls or not path.exists():
        return {}
    out: dict[str, str] = {}
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            for i in range(0, len(urls), 500):
                chunk = urls[i:i + 500]
                q = "SELECT url, payload FROM advert WHERE url IN (%s)" % ",".join("?" * len(chunk))
                for url, payload in conn.execute(q, chunk):
                    try:
                        p = json.loads(payload or "{}")
                    except ValueError:
                        continue
                    text = " ".join([p.get("text") or ""] + [x.get("text") or "" for x in p.get("packs") or []])
                    if text.strip():
                        out[url] = text
        finally:
            conn.close()
    except sqlite3.Error:
        return {}
    return out


def _has_closed(raw: Optional[str], today) -> bool:
    """True when a role's closing date has passed. A date without a year
    ("27 Nov") counts as passed if it fell in the last 90 days; the
    matcher's parser would roll it forward to next year instead."""
    import re as _re
    from datetime import datetime as _dt

    from date_utils import parse_closing_date  # type: ignore[import-not-found]

    if not raw or not raw.strip():
        return False
    parsed = parse_closing_date(raw)
    if parsed is None:
        return False
    d = parsed.date()
    if _re.search(r"\b20\d\d\b", raw):
        return d < today
    try:
        this_year = _dt(today.year, d.month, d.day).date()
    except ValueError:
        return False
    return this_year < today and (today - this_year).days <= 90


# Tagging ~1,500 roles takes a moment, so tags are cached until a source
# CSV or the advert cache changes (i.e. once per refresh).
_TAG_CACHE: dict = {"key": None, "tags": {}}


@router.get("/roles", response_model=BrowseResponse)
def browse_roles(
    source: Optional[str] = Query(None, description="source key, e.g. reach_scraper.py"),
    q: Optional[str] = Query(None, max_length=200),
    limit: int = Query(500, ge=1, le=5000),
    _user: dict = Depends(current_user),
) -> BrowseResponse:
    import sys

    matcher_dir = _PROJECT_ROOT / "backend" / "app" / "matcher"
    if str(matcher_dir) not in sys.path:
        sys.path.insert(0, str(matcher_dir))
    from datetime import date as _date

    from refresh_advertised_sources import _SCRAPERS  # type: ignore[import-not-found]
    from source_health import is_stale as _is_stale  # type: ignore[import-not-found]

    today = _date.today()
    needle = (q or "").strip().lower()
    sources: list[BrowseSource] = []
    roles: list[BrowseRole] = []
    raw_rows: list[dict] = []
    for display_name, script in _SCRAPERS:
        stem = script.removesuffix("_scraper.py").removesuffix(".py")
        path = _OUTPUTS_DIR / _CSV_NAME_OVERRIDES.get(script, f"{stem}_trustee_roles.csv")
        rows: list[dict] = []
        if path.exists():
            try:
                with path.open(encoding="utf-8") as fh:
                    rows = list(csv.DictReader(fh))
            except (OSError, csv.Error):
                rows = []
        stale = _is_stale(path) if path.exists() else False
        # Same rules as the matcher (1 Dec 2026): a source that hasn't
        # refreshed for 14 days is left out, and so is any role whose
        # closing date has passed.
        if stale:
            rows = []
        rows = [r for r in rows if (r.get("role_title") or "").strip() and not _has_closed(r.get("closing_date"), today)]
        sources.append(BrowseSource(source_key=script, source_name=display_name, count=len(rows), is_stale=stale))
        if source and source != script:
            continue
        for r in rows:
            title = (r.get("role_title") or "").strip()
            if needle and needle not in " ".join(
                (r.get(k) or "") for k in ("role_title", "charity_name", "location", "description")
            ).lower():
                continue
            desc = " ".join((r.get("description") or "").split())
            roles.append(BrowseRole(
                source_key=script,
                source_name=display_name,
                role_title=title,
                charity_name=r.get("charity_name") or None,
                location=r.get("location") or None,
                closing_date=r.get("closing_date") or None,
                time_commitment=r.get("time_commitment") or None,
                role_url=r.get("role_url") or None,
                summary=(desc[:280] + "…") if len(desc) > 280 else (desc or None),
            ))
            raw_rows.append(r)
    from role_first_seen import lookup as _seen_lookup  # type: ignore[import-not-found]
    from role_first_seen import record_all as _seen_record  # type: ignore[import-not-found]
    from role_first_seen import role_key as _seen_key  # type: ignore[import-not-found]
    from role_places import place_for  # type: ignore[import-not-found]
    from role_tags import tag_role  # type: ignore[import-not-found]

    # First-seen times for "Newest". The refresh records them; recording
    # here too covers per-source refreshes from the Sources panel.
    by_source: dict[str, list[dict]] = {}
    for r, raw in zip(roles, raw_rows, strict=True):
        by_source.setdefault(r.source_key, []).append(raw)
    seen_path = _OUTPUTS_DIR / "role_first_seen.sqlite"
    _seen_record(by_source.items(), path=seen_path)
    seen = _seen_lookup([_seen_key(r.source_key, raw) for r, raw in zip(roles, raw_rows, strict=True)], path=seen_path)

    advert_cache = _OUTPUTS_DIR / "advert_text_cache.sqlite"
    key = (
        tuple(sorted((p.name, p.stat().st_mtime) for p in _OUTPUTS_DIR.glob("*_trustee_roles.csv"))),
        advert_cache.stat().st_mtime if advert_cache.exists() else 0,
    )
    if _TAG_CACHE["key"] != key:
        _TAG_CACHE["key"], _TAG_CACHE["tags"] = key, {}
    cache: dict = _TAG_CACHE["tags"]
    missing = [r for r in roles if (r.role_url or r.role_title) not in cache]
    adverts = _advert_texts([r.role_url for r in missing if r.role_url])
    for r, raw in zip(roles, raw_rows, strict=True):
        k = r.role_url or r.role_title
        if k not in cache:
            cache[k] = tag_role(
                title=r.role_title,
                charity=r.charity_name or "",
                location=r.location or "",
                salary=raw.get("salary") or "",
                listing=raw.get("description") or "",
                advert=adverts.get(r.role_url or "", ""),
            )
            fixed = [g for g in cache[k]["regions"] if not g.startswith("Remote")]
            cache[k]["place"] = place_for(
                r.location or "", r.charity_name or "", fixed[0] if len(fixed) == 1 else None
            )
        tags = cache[k]
        r.salary = raw.get("salary") or None
        r.role_type = tags["role_type"]
        r.causes = tags["causes"]
        r.skills = tags["skills"]
        r.regions = tags["regions"]
        r.pay = tags["pay"]
        point = tags.get("place")
        if point:
            r.place, r.lat, r.lng = point["place"], point["lat"], point["lng"]
            r.place_precision = point["precision"]
        stamp = seen.get(_seen_key(r.source_key, raw))
        if stamp:
            r.first_seen = datetime.fromtimestamp(stamp, tz=timezone.utc).isoformat()
    total = len(roles)
    return BrowseResponse(sources=sources, roles=roles[:limit], total=total)
