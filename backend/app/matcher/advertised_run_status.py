"""
Status-file writer for the advertised refresh + match pipeline.

Mirrors `match_run_status.py` but for the advertised flow. The
advertised pipeline is much faster than unadvertised (~30-90s
total rather than 20+ minutes), so the progress reporting is at
coarser granularity — one tick per scraper (6) plus a final
"matching" tick (7 total).

This file owns one tiny JSON file per candidate:

    outputs/{candidate_id}_advertised_run_status.json

Both the refresh wrapper and the match step write to it; the API
exposes its contents via the status endpoint; the frontend polls
and renders a real progress bar.

Schema (subset of these keys may be present at any time):

    {
      "candidate_id":   str,
      "status":         "queued" | "refreshing" | "matching" |
                        "completed" | "failed",
      "stage_label":    str,         # human-readable current step
      "progress":       {"current": int, "total": int},
      "current_source": str,         # name of source currently scraping
      "started_at":     ISO 8601 UTC,
      "updated_at":     ISO 8601 UTC,
      "completed_at":   ISO 8601 UTC,
      "error":          str or null,
    }

A stale "running"-like entry whose `updated_at` is more than ~5
minutes old should be treated as failed by API consumers — the
advertised pipeline should never legitimately take that long.
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Retry budget for transient write failures. Same rationale as
# match_run_status — Windows file-share violation when atomic_write
# races the status-polling endpoint reading the same file. Bumped
# 3→10 attempts (50ms backoff) after Eoin's mark_cancelled writes
# kept getting eaten by the race, leaving the UI permanently stuck
# on "scanning" even though all matchers were dead.
_WRITE_RETRY_ATTEMPTS = 10
_WRITE_RETRY_BACKOFF_S = 0.05


# Project root anchor. Without this the paths below resolve against
# the current working directory, which means uvicorn started from
# `backend/` writes to `backend/outputs/` while a wrapper subprocess
# spawned with `cwd=<project_root>` writes to `<project_root>/outputs/`.
# Two different files, same logical thing, frontend reads one and
# wrapper writes the other → progress updates never reach the UI.
# Eoin hit this on 13 May 2026: refresh appeared frozen on "Starting
# refresh" forever; turned out the wrapper WAS updating its file mid-
# flight, just at a path uvicorn never read. Mirrors the same fix
# applied to the cost-tracker in commit 6a4e686.
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent.parent


def status_path_for(candidate_id: str) -> Path:
    """Filesystem path for a candidate's advertised-run status file."""
    return _PROJECT_ROOT / "outputs" / f"{candidate_id}_advertised_run_status.json"


# An advertised refresh run is a SINGLE pipeline event (refresh all
# scrapers, then re-score every candidate) — the per-candidate file
# layout dates from when "is anything running for this researcher"
# was the only question being asked. After M1.1.5 the answer matters
# globally (the candidates list page wants to show a banner; every
# candidate's detail page wants to show the bar) so we also write to
# a single global file alongside the per-candidate one. Per-candidate
# stays for backwards compatibility while the frontend transitions.
GLOBAL_STATUS_PATH = _PROJECT_ROOT / "outputs" / "global_advertised_run_status.json"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        fh.write(content)
    os.replace(tmp, path)


def write_status(candidate_id: str, **fields: Any) -> None:
    """Merge `fields` into the candidate's status file. Tolerant of a
    missing or corrupt existing file. Designed so a status-write
    hiccup never takes down the actual matcher run.

    Retries on transient OS errors so mark_cancelled doesn't lose
    races with the dying subprocess's file handle on Windows.
    """
    last_err: Exception | None = None
    for attempt in range(_WRITE_RETRY_ATTEMPTS):
        try:
            path = status_path_for(candidate_id)
            existing: dict[str, Any] = {}
            if path.exists():
                try:
                    with path.open(encoding="utf-8") as fh:
                        existing = json.load(fh)
                except (json.JSONDecodeError, OSError):
                    existing = {}

            existing.update(fields)
            existing["candidate_id"] = candidate_id
            existing["updated_at"] = _now_iso()

            _atomic_write(path, json.dumps(existing, indent=2))
            return
        except Exception as e:
            last_err = e
            if attempt + 1 < _WRITE_RETRY_ATTEMPTS:
                time.sleep(_WRITE_RETRY_BACKOFF_S)
                continue
    _ = last_err  # all retries exhausted; swallow so matcher never crashes


def mark_started(
    candidate_id: str,
    status: str,
    stage_label: str,
    *,
    pid: int | None = None,
) -> None:
    """Mark the start of a stage. Resets started_at and clears any
    previous completed_at / error / progress so the same status file
    can host multiple consecutive runs without manual cleanup.

    The progress reset matters: without it, a previous run's final
    "current=10 total=10" reading carries forward into a new run,
    causing the frontend bar to render 100% the moment the new run
    starts and stay there until the matcher writes its first
    progress update. Eoin caught this on the first live Sonnet run
    where the bar was stuck at 10/10 even though Sonnet was still
    chewing through 150 roles in the background. Resetting on
    mark_started gives the new run a clean slate.

    Wrapper subprocess passes `pid=os.getpid()` on its first call to
    establish itself as the single canonical pid writer. Subprocesses
    (match_advertised) call mark_started without pid, preserving the
    wrapper's pid in the file. See match_run_status.mark_started for
    the full write-up.
    """
    fields: dict[str, Any] = {
        "status": status,
        "stage_label": stage_label,
        "started_at": _now_iso(),
        "completed_at": None,
        "error": None,
        "progress": None,
        "current_source": None,
    }
    if pid is not None:
        fields["pid"] = pid
    write_status(candidate_id, **fields)


def mark_progress(
    candidate_id: str,
    current: int,
    total: int,
    *,
    current_source: str | None = None,
    stage_label: str | None = None,
) -> None:
    """Update the progress counter and (optionally) the current
    source / stage label. Doesn't change `status` — caller controls
    that via mark_started / mark_completed / mark_failed."""
    fields: dict[str, Any] = {
        "progress": {"current": current, "total": total},
    }
    if current_source is not None:
        fields["current_source"] = current_source
    if stage_label is not None:
        fields["stage_label"] = stage_label
    write_status(candidate_id, **fields)


def mark_completed(candidate_id: str) -> None:
    write_status(
        candidate_id,
        status="completed",
        completed_at=_now_iso(),
        error=None,
        stage_label="Completed",
    )


def mark_failed(candidate_id: str, error: str) -> None:
    write_status(
        candidate_id,
        status="failed",
        completed_at=_now_iso(),
        error=error,
    )


def mark_cancelled(candidate_id: str) -> None:
    """Mark the run as cancelled by user action. Distinct from
    `failed` so the frontend can show "Cancelled" rather than
    "Refresh failed" — the user knows they pressed the button.

    Also clears the pid so a future cancel doesn't try to kill a
    PID that's been reused by some other process on the host.
    """
    write_status(
        candidate_id,
        status="cancelled",
        completed_at=_now_iso(),
        error=None,
        stage_label="Cancelled",
        pid=None,
    )


# ----------------------------------------------------------------------
# Global status (single source of truth, no per-candidate keying)
# ----------------------------------------------------------------------
#
# An advertised refresh run is a single global event — the source CSVs
# are scraped once, then every candidate is re-scored. The per-candidate
# status file above is still written for backwards compatibility, but
# new readers should consume the global file instead. Same shape minus
# the `candidate_id` field.
#
# A status file existing on disk doesn't necessarily mean a run is in
# progress right now — a previous run's `completed_at` row sits there
# until the next run overwrites it. Readers should look at `status` and
# at `updated_at` staleness to decide whether to render a progress bar.

def write_global_status(**fields: Any) -> None:
    """Merge `fields` into the global status file. Same tolerance for
    a corrupt / missing existing file as the per-candidate writer.

    Intentionally has the same signature shape as `write_status`
    minus `candidate_id`, so the wrapper can mirror its writes
    almost line-for-line.
    """
    try:
        existing: dict[str, Any] = {}
        if GLOBAL_STATUS_PATH.exists():
            try:
                with GLOBAL_STATUS_PATH.open(encoding="utf-8") as fh:
                    existing = json.load(fh)
            except (json.JSONDecodeError, OSError):
                existing = {}

        existing.update(fields)
        existing["updated_at"] = _now_iso()

        _atomic_write(GLOBAL_STATUS_PATH, json.dumps(existing, indent=2))
    except Exception:
        pass


def mark_global_started(
    status: str,
    stage_label: str,
    *,
    pid: int | None = None,
) -> None:
    """Mark the start of a global advertised run.

    Wrapper subprocess passes `pid=os.getpid()` to establish itself as
    the single canonical pid writer (see mark_started write-up).
    Subprocesses (refresh_advertised_sources) call without pid,
    preserving the wrapper's pid in the file.
    """
    fields: dict[str, Any] = {
        "status": status,
        "stage_label": stage_label,
        "started_at": _now_iso(),
        "completed_at": None,
        "error": None,
        # Reset the previous run's progress so the bar doesn't jump
        # from "100%" of the last run to "5%" of this one.
        "progress": None,
        "current_source": None,
        "current_candidate": None,
    }
    if pid is not None:
        fields["pid"] = pid
    write_global_status(**fields)


def mark_global_progress(
    current: int,
    total: int,
    *,
    current_source: str | None = None,
    current_candidate: str | None = None,
    stage_label: str | None = None,
) -> None:
    fields: dict[str, Any] = {
        "progress": {"current": current, "total": total},
    }
    if current_source is not None:
        fields["current_source"] = current_source
    if current_candidate is not None:
        fields["current_candidate"] = current_candidate
    if stage_label is not None:
        fields["stage_label"] = stage_label
    write_global_status(**fields)


def mark_global_completed() -> None:
    """Mark the global refresh as cleanly completed.

    `last_successful_completed_at` is the field the sources-freshness
    endpoint reads — distinct from `completed_at` which gets written
    on cancel/fail too. Without this separation a cancelled refresh
    that ran 2 of 7 scrapers would still bump the displayed "Sources
    refreshed just now" timestamp (because some CSVs were touched
    before cancel), misleading the researcher into thinking the
    refresh succeeded.

    write_global_status merges fields rather than overwriting, so
    this field survives subsequent mark_global_started / cancelled /
    failed writes — exactly the persistence we need.
    """
    now = _now_iso()
    write_global_status(
        status="completed",
        completed_at=now,
        error=None,
        stage_label="Completed",
        last_successful_completed_at=now,
    )


def mark_global_failed(error: str) -> None:
    write_global_status(
        status="failed",
        completed_at=_now_iso(),
        error=error,
    )


def mark_global_cancelled() -> None:
    """Mark the global refresh-all run as cancelled by user action.
    Distinct from `failed` so the UI shows "Cancelled" rather than
    "Refresh failed" — the researcher knows they pressed the button.

    Clears the pid so a future cancel doesn't try to kill a PID that's
    been reused by some other process on the host.
    """
    write_global_status(
        status="cancelled",
        completed_at=_now_iso(),
        error=None,
        stage_label="Cancelled",
        pid=None,
    )


def read_global_status() -> dict[str, Any] | None:
    """Read the current global status, or None if no run has ever
    been recorded. Caller decides whether the status counts as
    "currently running" (the API endpoint applies a staleness check
    so a half-hour-old `refreshing` status doesn't keep the
    progress bar pinned forever)."""
    if not GLOBAL_STATUS_PATH.exists():
        return None
    try:
        with GLOBAL_STATUS_PATH.open(encoding="utf-8") as fh:
            return json.load(fh)
    except (json.JSONDecodeError, OSError):
        return None
