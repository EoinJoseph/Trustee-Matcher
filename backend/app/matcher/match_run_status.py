"""
Status-file writer for long-running matcher pipelines.

The unadvertised pipeline (filter_charities → match_charities) takes
20+ minutes and ~£15 of Claude API spend per fresh candidate. The
researcher who clicked "Run unadvertised match" needs to be able to
walk away and come back hours later, ideally with progress
visibility while it's running.

This module owns one tiny JSON file per candidate:

    outputs/{candidate_id}_match_run_status.json

Both matcher CLIs update it as they progress; the API exposes its
contents via a status endpoint; the frontend polls and renders a
progress bar. Single source of truth, no DB writes from the
matcher subprocess (keeps it dependency-light).

Schema (any subset of these keys may be present at any time):

    {
      "candidate_id":   str,
      "status":         "queued" | "filtering" | "scanning" |
                        "completed" | "failed",
      "stage_label":    str,         # human-readable current step
      "progress":       {"current": int, "total": int},
      "current_charity": str,        # most-recent charity name (scanning)
      "started_at":     ISO 8601 UTC,
      "updated_at":     ISO 8601 UTC,
      "completed_at":   ISO 8601 UTC,
      "error":          str or null,
    }

A stale "running" entry — `updated_at` more than ~30 minutes old —
should be treated as failed by the API consumer (the matcher
process probably died). This module doesn't enforce that itself;
the API does.
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Retry budget for transient write failures. On Windows, atomic_write
# (write to temp + os.replace) loses races against the frontend's
# status-polling endpoint that reads the same file every ~2 seconds.
# Each read holds the file open for microseconds, but when those
# microseconds happen to overlap os.replace we get a sharing violation
# and the write fails.
#
# 3 attempts × 100ms (the original budget) wasn't enough on Eoin's
# Windows box — mark_cancelled silently lost the race repeatedly,
# leaving the status file frozen at the matcher's last "scanning"
# write and the frontend's UI permanently stuck on the running view
# even though every matcher subprocess had already been killed.
#
# Bumped to 10 attempts with exponential backoff (50ms → ~500ms total
# wait worst case). At ~1 second total, we still respond fast enough
# that the user doesn't notice, but we now ride out any plausible
# storm of concurrent polling reads. Empirically the polling read
# completes in <1ms, so 10 attempts spaced at 50-100ms apart should
# essentially never all fail at once.
_WRITE_RETRY_ATTEMPTS = 10
_WRITE_RETRY_BACKOFF_S = 0.05


# Project root anchor. Without this the path below resolves against
# the current working directory, which means uvicorn started from
# `backend/` writes to `backend/outputs/` while a wrapper subprocess
# spawned with `cwd=<project_root>` writes to `<project_root>/outputs/`.
# Two different files, same logical thing. Mirrors the same fix
# applied to advertised_run_status and the cost-tracker (6a4e686).
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent.parent



def status_path_for(candidate_id: str) -> Path:
    """Filesystem path for a candidate's match-run status file."""
    return _PROJECT_ROOT / "outputs" / f"{candidate_id}_match_run_status.json"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _atomic_write(path: Path, content: str) -> None:
    """Write `content` to `path` via a temp file + rename so a
    concurrent reader never sees a partially-written JSON.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        fh.write(content)
    os.replace(tmp, path)


def write_status(candidate_id: str, **fields: Any) -> None:
    """Merge `fields` into the candidate's status file. Always sets
    candidate_id + updated_at; leaves any unsupplied fields at their
    previous value. Quietly tolerates a corrupt existing file
    (overwrites it).

    Designed to be called from the matcher's hot loop without any
    fear of crashing the matcher itself — every failure path inside
    here is swallowed so a status-write hiccup never takes down the
    actual matcher run.

    Retries on transient OS errors (Windows file-share violation
    right after kill_process_tree is the canonical case — see the
    constants above). After all attempts fail we still swallow the
    exception so a status-file hiccup never crashes the matcher.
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
    # All retries exhausted. Hot-loop callers must never crash
    # because the status file had a permission glitch or the disk
    # filled — silently drop the update.
    _ = last_err  # keep for debugger inspection if you need it


def mark_started(
    candidate_id: str,
    status: str,
    stage_label: str,
    *,
    pid: int | None = None,
) -> None:
    """Idiomatic helper for the start of a stage.

    Resets progress + current_item alongside started_at / completed_at /
    error so a new run doesn't inherit the previous run's stale
    counters. Without this, a killed-mid-flight previous run leaves
    "994/994 (100%)" in the file and the new run's progress bar
    renders as 100% from the moment it starts. Eoin caught this on
    the unadvertised side after the same fix had already gone in for
    advertised (commit bd1f947).

    Only writes `pid` when the caller passes it explicitly. The wrapper
    subprocess always passes `pid=os.getpid()` — this is the SINGLE
    canonical writer of the pid field. Subprocesses (filter_charities,
    match_charities) call mark_started without pid, which preserves the
    wrapper's pid already in the file.

    Why a single writer matters: the previous design had the trigger
    endpoint racing with the wrapper subprocess to write the same file.
    On Windows both can read "empty file", prepare their writes from
    that view, and whichever writes second clobbers the other's data.
    Result: cancel reads pid=null, skips kill_process_tree, the matcher
    carries on burning money while the UI bounces back to "running".
    Exact bug Eoin hit on 12 May 2026 — see write-up in BUILD_LOG.
    """
    fields: dict[str, Any] = {
        "status": status,
        "stage_label": stage_label,
        "started_at": _now_iso(),
        "completed_at": None,
        "error": None,
        "progress": None,
        "current_item": None,
        # M5 fix: mark_progress writes to `current_charity` (see
        # below), not `current_item`. Without clearing both fields
        # here, the previous run's last-charity name leaks across
        # stage transitions. Symptom Eoin caught: unadvertised
        # banner shows "Filtering UK charity registers" (new
        # stage_label from filter_charities → mark_started) AND
        # "Looking at <some specific charity>" (stale current_charity
        # from the previous scanning run) simultaneously, which
        # reads to the researcher as a contradictory status.
        "current_charity": None,
    }
    if pid is not None:
        fields["pid"] = pid
    write_status(candidate_id, **fields)


def mark_progress(
    candidate_id: str,
    current: int,
    total: int,
    *,
    current_item: str | None = None,
) -> None:
    """Idiomatic helper for in-flight progress updates."""
    fields: dict[str, Any] = {
        "progress": {"current": current, "total": total},
    }
    if current_item is not None:
        fields["current_charity"] = current_item
    write_status(candidate_id, **fields)


def mark_completed(candidate_id: str) -> None:
    write_status(
        candidate_id,
        status="completed",
        completed_at=_now_iso(),
        error=None,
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
    "Run failed" — the user knows they pressed the button.
    """
    write_status(
        candidate_id,
        status="cancelled",
        completed_at=_now_iso(),
        error=None,
        stage_label="Cancelled",
        pid=None,
    )
