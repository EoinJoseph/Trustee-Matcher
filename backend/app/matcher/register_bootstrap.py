"""
Auto-bootstrap the CCEW charity register on first boot (task #93).

Before #93 the production Docker image baked the 1.1 GB of CCEW
publicextract JSON into the image (`COPY data/raw ./data/raw` in
the Dockerfile). That made the image 1.7 GB instead of ~600 MB
and held an extra ~1 GB of RAM as OS file cache on the Fly VM.

After #93 the image ships without CCEW JSON. On first container
boot — or whenever the charity_register table is empty — this
module downloads the latest publicextract from the Charity
Commission's blob storage and runs the ingest script to populate
Postgres. After that, the matcher's SQL path takes over and the
JSON files can be deleted from disk (the import script does this
naturally — the zip files are removed after extraction).

Why this lives in the matcher dir (not scripts/)
-------------------------------------------------
The matcher modules import each other directly via the matcher
dir being on sys.path (see conftest.py + pyproject.toml). Putting
the bootstrap logic here means filter_charities.py can call it
with `from register_bootstrap import bootstrap_ccew_if_needed`
without any path gymnastics. The boot-time hook in
backend/app/main.py uses the `app.matcher.register_bootstrap`
import path instead — both work because the matcher dir is on
sys.path under both invocation styles.

Why a background thread on boot
-------------------------------
The download is 3-6 minutes; the ingest is 3-6 minutes. Blocking
uvicorn startup for that long would fail Fly's healthcheck and
the machine would be killed before it could finish. So we kick
off the bootstrap in a daemon thread and let uvicorn serve other
endpoints (auth, candidates list, etc.) while the register
populates. The unadvertised pipeline blocks on the same
threading.Lock so it cooperates if a researcher hits Score
mid-bootstrap.
"""
from __future__ import annotations

import logging
import sys
import threading
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


# Module-level lock — only one bootstrap can run at a time. Both the
# lifespan boot hook AND the matcher's first unadvertised call go
# through this, so we don't accidentally download CCEW twice or
# UPSERT in parallel against the same rows.
_bootstrap_lock = threading.Lock()

# Flag set once a successful bootstrap completes for this process,
# so subsequent calls short-circuit without even hitting Postgres.
# `is_register_loaded()` is the source of truth (works across
# processes), but this avoids hammering it on every matcher call.
_bootstrap_done_in_process = False


def _data_dir() -> Path:
    """Where the import script reads from. Same anchor pattern as
    filter_charities.DATA_DIR — absolute, CWD-independent.
    """
    here = Path(__file__).resolve().parent
    # matcher/ -> app/ -> backend/ -> repo root
    return here.parent.parent.parent / "data" / "raw"


def bootstrap_ccew_if_needed(force: bool = False) -> bool:
    """Download + ingest CCEW into Postgres if the register is empty.

    Returns True if the register is loaded by the time this function
    exits (either it was already loaded, or this call populated it).
    Returns False if bootstrap was attempted but failed — in which
    case filter_charities.py falls back to its pandas path (which
    will ALSO fail without JSON on disk, but that surfaces the issue
    loudly to the researcher rather than silently).

    Pass force=True to re-run the bootstrap even if the register is
    already loaded (use this for weekly refresh once we wire the
    Fly cron — task #128).
    """
    global _bootstrap_done_in_process

    # Fast path: this process already saw a successful bootstrap and
    # the caller didn't force a re-run. Skip without locking.
    if _bootstrap_done_in_process and not force:
        return True

    # Serialise: only one bootstrap at a time across the process.
    with _bootstrap_lock:
        # Re-check inside the lock — another thread may have just
        # finished while we were waiting.
        if _bootstrap_done_in_process and not force:
            return True

        from charity_register_sql import is_register_loaded

        if not force and is_register_loaded():
            logger.info(
                "register_bootstrap: charity_register already populated, "
                "skipping download + ingest"
            )
            _bootstrap_done_in_process = True
            return True

        logger.info(
            "register_bootstrap: charity_register empty, downloading + "
            "ingesting CCEW publicextract — this takes 5-10 minutes "
            "on a fresh deploy"
        )

        try:
            _download_ccew()
        except Exception:
            logger.exception(
                "register_bootstrap: CCEW download failed — matcher will "
                "fall back to pandas path which also needs the JSON files. "
                "Re-run manually via `fly ssh console -C 'python "
                "backend/app/matcher/download_register.py'`."
            )
            return False

        try:
            _ingest_ccew()
        except Exception:
            logger.exception(
                "register_bootstrap: CCEW ingest into Postgres failed. "
                "JSON files are on disk but charity_register table is "
                "empty or partial. Re-run manually via `fly ssh console "
                "-C 'python scripts/import_charity_register.py "
                "--data-dir data/raw'`."
            )
            return False

        _bootstrap_done_in_process = True
        logger.info(
            "register_bootstrap: CCEW download + ingest complete. "
            "Unadvertised matcher will now use the SQL fast path."
        )
        return True


def _download_ccew() -> None:
    """Call into the existing download_register.py to fetch the CCEW
    publicextract zips and extract them into data/raw/.

    The helper is idempotent — files that already exist are skipped,
    so a partial download from a previous attempt picks up cleanly.
    """
    # Make backend dir + matcher dir importable. matcher modules import
    # each other directly (no `app.matcher.` prefix), so we have to
    # mirror that for the dynamic import below.
    matcher_dir = Path(__file__).resolve().parent
    if str(matcher_dir) not in sys.path:
        sys.path.insert(0, str(matcher_dir))

    # Anchor RAW_DIR to the project root so the download script writes
    # where the ingest expects to read. download_register.py uses a
    # module-level `RAW_DIR = Path("data/raw")` that resolves against
    # CWD, so we override it before calling main().
    import download_register as dr
    dr.RAW_DIR = _data_dir()
    dr.RAW_DIR.mkdir(parents=True, exist_ok=True)
    dr.main()


def _ingest_ccew() -> None:
    """Run the three import functions in scripts/import_charity_register.py
    against the just-downloaded JSON. Same UPSERT logic as the manual
    `fly ssh console` invocation — safe to re-run, no truncation.
    """
    # scripts/ isn't normally on sys.path; add it before importing.
    here = Path(__file__).resolve().parent
    # matcher/ -> app/ -> backend/ -> repo root -> scripts/
    repo_root = here.parent.parent.parent
    scripts_dir = repo_root / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))

    # Make backend/ importable too — the ingest script imports app.db.
    backend_dir = here.parent.parent
    if str(backend_dir) not in sys.path:
        sys.path.insert(0, str(backend_dir))

    import import_charity_register as imp

    data_dir = _data_dir()
    # Each importer logs its own progress; rely on those for visibility.
    imp.import_charity_register(data_dir=data_dir)
    imp.import_charity_classification(data_dir=data_dir)
    imp.import_charity_area_of_operation(data_dir=data_dir)


def start_background_bootstrap() -> Optional[threading.Thread]:
    """Kick off the bootstrap on a daemon thread. Returns the thread
    handle so the caller can join() if needed, or None if a bootstrap
    is already running.

    Designed for the FastAPI lifespan hook — uvicorn boot stays fast
    (~1 sec to start serving) while the data populates in the
    background. If the unadvertised matcher fires before this thread
    finishes, it joins on the same lock and waits.
    """
    if _bootstrap_done_in_process:
        return None

    thread = threading.Thread(
        target=bootstrap_ccew_if_needed,
        name="ccew-bootstrap",
        daemon=True,  # don't keep the process alive on shutdown
    )
    thread.start()
    return thread


# -----------------------------------------------------------------
# Monthly CCEW refresh (3 Nov 2026)
# -----------------------------------------------------------------
#
# The bootstrap above only runs when charity_register is EMPTY, so
# the England & Wales register loaded on 21 May 2026 was never
# refreshed: new charities, closures and income changes since then
# were invisible to the Charity websites pipeline. This refreshes it
# when the last successful ingest is older than CCEW_MAX_AGE_DAYS.
#
# Safe to run on the 2 GB backend: the importer streams the JSON and
# UPSERTs in batches (no TRUNCATE), so matching keeps working against
# the old rows while the new ones land. Only the three files the
# matcher uses are downloaded (~1.1 GB on disk), and they're deleted
# afterwards. The last-ingest time lives on the persistent volume, so
# a redeploy doesn't trigger a needless re-download.

import json as _json  # noqa: E402
import os as _os  # noqa: E402
from datetime import datetime as _dt  # noqa: E402
from datetime import timezone as _tz  # noqa: E402

CCEW_MAX_AGE_DAYS = 30
_CCEW_FILES = (
    "publicextract.charity.zip",
    "publicextract.charity_classification.zip",
    "publicextract.charity_area_of_operation.zip",
)


def _ccew_stamp_path() -> Path:
    return Path(__file__).resolve().parent.parent.parent.parent / "outputs" / "ccew_last_ingest.json"


def ccew_last_ingest() -> Optional[_dt]:
    """When CCEW was last ingested successfully, or None if unknown."""
    try:
        data = _json.loads(_ccew_stamp_path().read_text(encoding="utf-8"))
        ts = _dt.fromisoformat(data["at"])
        return ts if ts.tzinfo else ts.replace(tzinfo=_tz.utc)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def ccew_is_stale(now: Optional[_dt] = None) -> bool:
    last = ccew_last_ingest()
    if last is None:
        return True
    return ((now or _dt.now(_tz.utc)) - last).days >= CCEW_MAX_AGE_DAYS


def _clear_ccew_files() -> None:
    raw = _data_dir()
    for name in _CCEW_FILES:
        for p in (raw / name, raw / name.replace(".zip", ".json")):
            try:
                p.unlink()
            except OSError:
                pass


def refresh_ccew_if_stale(force: bool = False) -> str:
    """Re-download and re-ingest CCEW if it's over 30 days old.
    Never raises; returns a one-line outcome for the logs."""
    if not force and not ccew_is_stale():
        return f"CCEW fresh (last ingest {ccew_last_ingest():%d %b %Y})"
    if not _bootstrap_lock.acquire(blocking=False):
        return "CCEW refresh skipped: a bootstrap or refresh is already running"
    try:
        matcher_dir = Path(__file__).resolve().parent
        if str(matcher_dir) not in sys.path:
            sys.path.insert(0, str(matcher_dir))
        import download_register as dr

        dr.RAW_DIR = _data_dir()
        dr.RAW_DIR.mkdir(parents=True, exist_ok=True)
        _clear_ccew_files()  # the downloader skips files that already exist
        logger.info("register_bootstrap: refreshing CCEW (download + UPSERT, ~10 min)")
        for name in _CCEW_FILES:
            dr.download_file(name, dr.FILES.get(name, name))
            dr.extract_zip(name)
        _ingest_ccew()
        stamp = _ccew_stamp_path()
        stamp.parent.mkdir(parents=True, exist_ok=True)
        tmp = stamp.with_suffix(".tmp")
        tmp.write_text(_json.dumps({"at": _dt.now(_tz.utc).isoformat(timespec="seconds")}), encoding="utf-8")
        _os.replace(tmp, stamp)
        return "CCEW refreshed"
    except Exception as exc:  # noqa: BLE001
        logger.exception("register_bootstrap: CCEW refresh failed; existing rows kept")
        return f"CCEW refresh failed: {type(exc).__name__}: {exc}"
    finally:
        _clear_ccew_files()
        _bootstrap_lock.release()


def start_background_ccew_refresh() -> threading.Thread:
    """Run refresh_ccew_if_stale on a daemon thread (startup hook)."""
    def _run() -> None:
        # Let the empty-table bootstrap (if any) go first.
        bootstrap_ccew_if_needed()
        print(f"  register_bootstrap: {refresh_ccew_if_stale()}")

    t = threading.Thread(target=_run, name="ccew-refresh", daemon=True)
    t.start()
    return t
