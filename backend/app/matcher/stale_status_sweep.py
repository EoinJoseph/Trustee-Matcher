"""
Startup sweep: mark orphaned matcher status files as stale.

When the API spawns a matcher subprocess (advertised or unadvertised)
the subprocess writes status updates to `outputs/{cid}_*_run_status.json`
as it goes. If the subprocess gets killed externally (taskkill, OOM,
host reboot, Ctrl+C on uvicorn that leaves orphans on Windows) the
status file is left in its last-written "in-flight" state. The
frontend polls it, sees "scanning", shows a running banner that
never resolves.

This sweep runs once at uvicorn startup and walks every status file
in `outputs/`. Any whose `status` is in an in-flight value AND whose
`updated_at` is older than the stale threshold gets marked
`status="stale"` so the frontend renders correctly.

Why startup and not continuously: on a fresh boot the only way a
status file can be in-flight is if a previous process died without
cleaning up. Once uvicorn is alive it manages its own subprocesses;
if one of those dies mid-flight the next request that polls status
will hit the existing in-flight-vs-time logic in the status endpoint
itself (`_STALE_RUN_AFTER_SECONDS` checks). The startup sweep is the
belt-and-braces case for "uvicorn isn't running yet so nothing's
checking".

Read-only on the underlying status content — we touch only the
`status` and add a `stale_after_seconds` field. Other fields
(progress, started_at, etc.) are preserved so a researcher
inspecting the file can see what state the run was in when it died.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

# Status values that mean "matcher subprocess thinks it's still
# working". If the file says any of these and the last update is
# older than the threshold, the subprocess must have died — flip
# to "stale".
_IN_FLIGHT_STATUSES = {
    "queued",
    "refreshing",
    "matching",
    "scanning",
    "filtering",
}

# How old an in-flight status's `updated_at` must be before we treat
# it as dead. 10 minutes is generous — the slowest scrape pass
# (Reach paginated through 80+ pages) is ~3 min and the unadvertised
# matcher writes progress every 5 charities so even a slow scan
# refreshes faster than this.
_STALE_THRESHOLD = timedelta(minutes=10)


def _outputs_dir(project_root: Path) -> Path:
    """Where the matcher writes status files. Centralised so a future
    refactor that changes the layout only needs to touch this one
    spot.
    """
    return project_root / "outputs"


def _status_files(outputs_dir: Path) -> Iterable[Path]:
    """Match every per-candidate status JSON file the matcher writes.

    Two known patterns:
      - {candidate_id}_match_run_status.json     (unadvertised)
      - {candidate_id}_advertised_run_status.json (advertised)

    Also picks up the global advertised file for completeness:
      - global_advertised_run_status.json
    """
    patterns = [
        "*_match_run_status.json",
        "*_advertised_run_status.json",
        "global_advertised_run_status.json",
    ]
    for pattern in patterns:
        yield from outputs_dir.glob(pattern)


def _parse_updated_at(payload: dict) -> datetime | None:
    """Pull a tz-aware datetime out of the file's updated_at field.

    Status files are written with `datetime.now(timezone.utc).isoformat()`
    (advertised) or `datetime.now().isoformat()` (unadvertised). Be
    defensive about both shapes.
    """
    raw = payload.get("updated_at") or payload.get("started_at")
    if not raw:
        return None
    try:
        ts = datetime.fromisoformat(raw)
    except (TypeError, ValueError):
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts


def sweep_once(
    project_root: Path,
    *,
    now: datetime | None = None,
    threshold: timedelta = _STALE_THRESHOLD,
) -> int:
    """Walk every status file, mark stale in-flight ones. Returns
    the number of files updated.

    `now` and `threshold` injectable for tests. Production callers
    just call `sweep_once(project_root)` and the sensible defaults
    kick in.
    """
    outputs_dir = _outputs_dir(project_root)
    if not outputs_dir.exists():
        return 0

    wall_now = (now or datetime.now(timezone.utc))
    if wall_now.tzinfo is None:
        wall_now = wall_now.replace(tzinfo=timezone.utc)

    updated = 0
    for path in _status_files(outputs_dir):
        try:
            with path.open(encoding="utf-8") as fh:
                payload = json.load(fh)
        except (OSError, json.JSONDecodeError):
            # Corrupt or unreadable file — skip rather than crash
            # the boot. The status endpoint will 500 on read, which
            # is a clearer signal than refusing to start uvicorn.
            continue

        status = payload.get("status")
        if status not in _IN_FLIGHT_STATUSES:
            continue

        ts = _parse_updated_at(payload)
        if ts is None:
            # No timestamp — can't tell if it's stale. Leave alone.
            continue

        age = wall_now - ts
        if age < threshold:
            # Run is recent enough that we shouldn't assume it's
            # dead. The startup case we're catching is "uvicorn
            # restarted; everything from the previous process is
            # orphan" — those are always >10 min old by definition.
            continue

        # Mark stale. Preserve other fields so a researcher can see
        # what state the run was in when it died.
        payload["status"] = "stale"
        payload["stale_after_seconds"] = int(age.total_seconds())
        payload["completed_at"] = wall_now.isoformat(timespec="seconds")

        try:
            tmp = path.with_suffix(path.suffix + ".tmp")
            with tmp.open("w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2)
            tmp.replace(path)
            updated += 1
        except OSError:
            # Can't write — skip. Status endpoint will still apply
            # its own stale-age logic on read.
            continue

    return updated
