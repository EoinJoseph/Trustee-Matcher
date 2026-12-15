"""
Per-source operational status metadata for the advertised sources panel.

Background
----------

The Sources panel in the frontend (`SourcesPanel.tsx`) shows every
registered advertised scraper, with its role count and last-refresh
timestamp. Some scrapers are KNOWN to be currently non-functional —
the sites either block cloud-provider IPs (Madgex, Cloudflare), or
have been deliberately retired, or are pending an upgrade to
Playwright. Surfacing that to the researcher matters: a "0 roles"
row otherwise looks like a recent failure rather than a known issue,
and the researcher might submit the same "you're missing Guardian
Jobs!" feedback every time.

This module is the single source of truth for that operational
state. Each entry maps a scraper's source_key (the script filename
in `_SCRAPERS`, e.g. `odgers_scraper.py`) to a status + reason.

Sources NOT listed here default to `"active"`. Adding a new entry
moves that source to the "Not working" tab on the panel.

Schema
------

    status: "blocked" | "deprecated" | "investigating"
    reason: short human-readable explanation, surfaced under the
            source name on the "Not working" tab.

`status` is not currently used to gate behaviour anywhere else —
it's purely a UI hint today. The orchestrator (`_SCRAPERS` in
`refresh_advertised_sources.py`) is still the source of truth for
which scrapers actually run during a refresh-all. Listing a source
here does NOT remove it from the orchestrator — that's done by
removing it from `_SCRAPERS`.

If a scraper is genuinely retired (removed from `_SCRAPERS`), we
still want it in the panel as a "deprecated" entry so researchers
can see what's been cut. The Sources panel renders deprecated
entries on the "Not working" tab even though the orchestrator
doesn't know about them — see the merge logic in
`backend/app/api/sources.py`.
"""

from __future__ import annotations

from typing import TypedDict


class SourceStatusEntry(TypedDict):
    """One entry in the status table."""

    status: str  # "blocked" | "deprecated" | "investigating"
    reason: str  # short human-readable explanation


# The status table. source_key matches the script filename in
# `_SCRAPERS` from `refresh_advertised_sources.py`.
#
# Keep entries here even when the scraper has been retired from
# `_SCRAPERS` — the panel surfaces them under "Not working" so the
# researcher can see what's been cut and why.
SOURCE_STATUS: dict[str, SourceStatusEntry] = {
    # ─── Currently blocked (still wired in the orchestrator but
    #     known to return 0 / 403 from cloud-hosted scrapes) ──────
    "guardian_scraper.py": {
        "status": "blocked",
        "reason": (
            "Madgex platform blocks cloud-provider IPs. Bypass attempts "
            "(curl_cffi, JSON API, realistic headers) parked in task #176."
        ),
    },
    "charity_job_finder_scraper.py": {
        "status": "blocked",
        "reason": (
            "Madgex platform blocks cloud-provider IPs. Same as Guardian Jobs."
        ),
    },
    # Charity People was listed as blocked until 1 Dec 2026; it now
    # scrapes fine from Fly (2 open trustee roles that day), so it's
    # back to active and no longer listed here.
    "unjobs_scraper.py": {
        "status": "blocked",
        "reason": (
            "Cloudflare-protected; same as Charity People."
        ),
    },
    # ─── Investigated and not wired in (cloud-IP blocked) ─────
    # Indeed UK: investigated 10 June 2026 per researcher request
    # (Jane Doe found a trustee role on Indeed UK 9 June and wanted
    # the coverage). Tried RSS endpoints (/rss?q=trustee... three
    # variants) and the HTML jobs page with realistic Chrome
    # headers + Sec-Fetch-* set. ALL returned HTTP 403 with a
    # Cloudflare "Security Check - Indeed.com" interstitial
    # (~60KB body, no <item>, no job markers). Indeed routes
    # cloud-provider IPs (Fly's outbound is on their blocklist)
    # through a JS-challenge wall before any HTML/RSS is served.
    # Listed here as `blocked` (NOT in `_SCRAPERS`) so the
    # "Not working" tab surfaces it with an honest reason —
    # otherwise the next researcher to ask about Indeed gets
    # the same 30-min investigation rerun from scratch.
    "indeed_uk_scraper.py": {
        "status": "blocked",
        "reason": (
            "Indeed aggressively blocks cloud-provider IPs (Fly's outbound "
            "is on their blocklist). Tried RSS feed (3 URL variants) and "
            "direct HTML with realistic browser headers — all returned 403 "
            "with a Cloudflare 'Security Check' interstitial. Bypass would "
            "require a residential proxy (paid service like Bright Data "
            "~£5-20/month) OR Indeed's official Publisher API (requires "
            "partner approval). Parked until Jane Doe specifically asks for "
            "Indeed coverage as a primary need rather than nice-to-have."
        ),
    },
    # ─── Deprecated (already retired from the orchestrator) ─────
    "women_on_boards_scraper.py": {
        "status": "deprecated",
        "reason": (
            "Public vacancy board closed: nonexecutiveroles.com now "
            "redirects to Nurole's paid members-only community. Retired "
            "3 Nov 2026. Its last roles (1 June) no longer reach matches."
        ),
    },
    "times_appointments_scraper.py": {
        "status": "deprecated",
        "reason": (
            "Aggressively blocked + Playwright-only. Retired 8 May per #58."
        ),
    },
    "civil_society_scraper.py": {
        "status": "deprecated",
        "reason": (
            "Site relaunched on a new platform; selectors broke. Retired "
            "8 May per #58."
        ),
    },
}


# Display names for deprecated sources that are NOT in `_SCRAPERS`
# anymore. The Sources panel needs SOMETHING to render as the
# source's name on the "Not working" tab; without this it'd just be
# the bare script filename.
DEPRECATED_DISPLAY_NAMES: dict[str, str] = {
    "times_appointments_scraper.py": "Times Appointments",
    "civil_society_scraper.py": "Civil Society Jobs",
    "women_on_boards_scraper.py": "Women on Boards",
    # Indeed UK was investigated 10 June 2026 but never wired into
    # `_SCRAPERS` because every fetch path returned 403. The display
    # name lets the "Not working" tab render the row — the SOURCE_STATUS
    # entry above carries the reason.
    "indeed_uk_scraper.py": "Indeed UK",
}


def get_status_for(script: str) -> SourceStatusEntry | None:
    """Return the status entry for a source, or None if active.

    `script` is the scraper filename as it appears in `_SCRAPERS`
    (e.g. `"odgers_scraper.py"`).
    """
    return SOURCE_STATUS.get(script)


def is_active(script: str) -> bool:
    """True if the source has no non-active status entry."""
    return script not in SOURCE_STATUS


# Sources that refuse cloud-server IPs but work through the residential
# proxy (website_scanner.proxy_for). Once SCRAPER_PROXY_URL is set they
# stop being reported as blocked, and their real scrape results show.
PROXY_UNBLOCKS = {
    "guardian_scraper.py",
    "charity_job_finder_scraper.py",
    "unjobs_scraper.py",
    "indeed_uk_scraper.py",
}


def effective_status() -> dict[str, SourceStatusEntry]:
    """SOURCE_STATUS, minus the blocked sources the proxy now reaches."""
    import os

    if not os.environ.get("SCRAPER_PROXY_URL", "").strip():
        return dict(SOURCE_STATUS)
    return {k: v for k, v in SOURCE_STATUS.items() if k not in PROXY_UNBLOCKS}
