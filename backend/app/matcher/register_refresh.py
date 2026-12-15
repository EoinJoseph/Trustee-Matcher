"""
Download the Scottish (OSCR) and Northern Ireland (CCNI) charity
registers onto the server, and keep them fresh.

Why (3 Nov 2026)
----------------

Until now both files were copied into the Docker image from Eoin's
laptop (`data/raw/oscr`, `data/raw/ccni`). That had three problems:

- They're not in git, so a fresh clone couldn't deploy at all.
- The production CCNI folder was empty, so Northern Ireland charities
  were never in Charity websites matches.
- The OSCR file was from 2 May and never refreshed.

Both regulators publish a full download at a stable URL (found
3 Nov 2026):

- OSCR: https://www.oscr.org.uk/download/charity-register
  (zip containing `CharityExport-<DD-Mon-YYYY>.csv`, ~9 MB)
- CCNI: the "Export to CSV" link on charitycommissionni.org.uk's
  charity search, with an empty search = the whole register
  (`charitydetails_<timestamp>.csv`, ~10 MB)

`ensure_fresh()` downloads each one when the local copy is missing or
older than `MAX_AGE_DAYS`, writing the same filenames the loaders
already look for. It runs in a background thread at startup and again
on each daily refresh. A failed download leaves the existing file in
place; the matcher logs "No OSCR/CCNI CSV found" and carries on
without that nation if there's no file at all.
"""

from __future__ import annotations

import io
import os
import threading
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

DATA_DIR = Path(__file__).resolve().parent.parent.parent.parent / "data" / "raw"
OSCR_DIR = DATA_DIR / "oscr"
CCNI_DIR = DATA_DIR / "ccni"

OSCR_URL = "https://www.oscr.org.uk/download/charity-register"
CCNI_URL = (
    "https://www.charitycommissionni.org.uk/api/charity-search/"
    "exportSearchResultsToCsv/?homePageId=c0884e5e-b621-4563-a378-2b313e15c74a"
    "&pageNumber=1&sortOption=Rank%3Basc&searchText="
)

MAX_AGE_DAYS = 7
_TIMEOUT = 180.0
_lock = threading.Lock()
_USER_AGENT = "TrusteesUnlimitedMatcher/0.1 (+https://step-on-board.fly.dev)"


def _newest(folder: Path, pattern: str) -> Optional[Path]:
    if not folder.exists():
        return None
    files = sorted(folder.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True)
    return files[0] if files else None


def _is_fresh(path: Optional[Path], max_age_days: float) -> bool:
    if path is None:
        return False
    return (time.time() - path.stat().st_mtime) < max_age_days * 86400


def _replace_files(folder: Path, pattern: str, keep: Path) -> None:
    """Delete older snapshots so the folder holds one current file."""
    for old in folder.glob(pattern):
        if old != keep:
            try:
                old.unlink()
            except OSError:
                pass


def _get(url: str) -> bytes:
    import httpx

    resp = httpx.get(
        url,
        headers={"User-Agent": _USER_AGENT},
        timeout=_TIMEOUT,
        follow_redirects=True,
    )
    resp.raise_for_status()
    return resp.content


def extract_oscr_csv(zip_bytes: bytes) -> tuple[str, bytes]:
    """Return (filename, csv_bytes) of the CSV inside OSCR's zip."""
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        csvs = [n for n in zf.namelist() if n.lower().endswith(".csv")]
        if not csvs:
            raise ValueError("OSCR zip contained no CSV")
        name = csvs[0]
        data = zf.read(name)
    base = Path(name).name
    if not base.startswith("CharityExport-"):
        base = f"CharityExport-{datetime.now(timezone.utc):%d-%b-%Y}.csv"
    return base, data


def looks_like_ccni_csv(data: bytes) -> bool:
    head = data[:400].decode("utf-8-sig", errors="replace")
    return "Reg charity number" in head and "Charity name" in head


def refresh_oscr(force: bool = False) -> str:
    current = _newest(OSCR_DIR, "CharityExport-*.csv")
    if not force and _is_fresh(current, MAX_AGE_DAYS):
        return f"OSCR fresh ({current.name})"
    name, data = extract_oscr_csv(_get(OSCR_URL))
    if len(data) < 1_000_000:
        raise ValueError(f"OSCR CSV suspiciously small ({len(data)} bytes)")
    OSCR_DIR.mkdir(parents=True, exist_ok=True)
    target = OSCR_DIR / name
    tmp = target.with_suffix(".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, target)
    _replace_files(OSCR_DIR, "CharityExport-*.csv", target)
    return f"OSCR downloaded ({name}, {len(data) // 1024} KB)"


def refresh_ccni(force: bool = False) -> str:
    current = _newest(CCNI_DIR, "charitydetails_*.csv")
    if not force and _is_fresh(current, MAX_AGE_DAYS):
        return f"CCNI fresh ({current.name})"
    data = _get(CCNI_URL)
    if not looks_like_ccni_csv(data):
        raise ValueError("CCNI download wasn't the register CSV (site changed?)")
    CCNI_DIR.mkdir(parents=True, exist_ok=True)
    name = f"charitydetails_{datetime.now(timezone.utc):%Y_%m_%d_%H_%M_%S}.csv"
    target = CCNI_DIR / name
    tmp = target.with_suffix(".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, target)
    _replace_files(CCNI_DIR, "charitydetails_*.csv", target)
    return f"CCNI downloaded ({name}, {len(data) // 1024} KB)"


def ensure_fresh(force: bool = False) -> list[str]:
    """Refresh both registers if needed. Never raises."""
    results: list[str] = []
    with _lock:
        for label, fn in (("OSCR", refresh_oscr), ("CCNI", refresh_ccni)):
            try:
                results.append(fn(force=force))
            except Exception as exc:  # noqa: BLE001
                results.append(f"{label} refresh failed: {type(exc).__name__}: {exc}")
    for line in results:
        print(f"  register_refresh: {line}")
    return results


def start_background() -> threading.Thread:
    t = threading.Thread(target=ensure_fresh, name="register-refresh", daemon=True)
    t.start()
    return t
