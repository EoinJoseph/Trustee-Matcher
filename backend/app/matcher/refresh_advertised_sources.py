"""
Refresh every advertised-source CSV by re-running each scraper.

Architecture:

    Researcher clicks "Run advertised match" in the web UI
        ↓
    API spawns refresh_advertised_sources.py
        ↓
    Each registered scraper runs in sequence, fetching live and
    writing its own outputs/<source>_trustee_roles.csv
        ↓
    API spawns match_advertised.py
        ↓
    match_advertised reads every *_trustee_roles.csv and produces
    the candidate-specific scored output.

Why this exists:
    Without it, the source CSVs only refresh when someone manually
    runs each scraper script. That's fine for development but means
    the live web app would serve stale data: if Reach added a new
    trustee role this morning, no researcher would see it until
    someone manually ran reach_scraper.py.

    Refreshing before every match guarantees the researcher sees
    the freshest possible state at the moment they ask. Per-scraper
    runtime is tiny (one HTTP request + parse, typically ~2-5
    seconds per source), so the whole refresh adds maybe 30-60
    seconds total — the advertised match itself is ~2 seconds, so
    most of the wait is the refresh.

Failure handling:
    Each scraper is run as an independent subprocess. If any one
    scraper fails (network blip, site redesign, regex drift), the
    others still run and the match still produces useful output.
    Failed sources keep their previous CSV — better stale than
    missing entirely. We log the failure to stderr so uvicorn /
    Fly logs surface it.

Usage:
    python backend/app/matcher/refresh_advertised_sources.py

The `--candidate` flag is accepted for symmetry with the other
matcher scripts (so the API can pass it the same way), but this
script doesn't actually use it — refresh is candidate-agnostic;
the same source CSVs serve every candidate.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

import advertised_run_status as status
import source_health

# Each registered scraper is a (display_name, script_filename) pair.
# Add a new scraper here once it has a working scrape_all() +
# write_csv() and a __main__ entry point that runs both. That's the
# only place the wrapper needs to change.
#
# Order is the order we'll run them in. Putting the fast / reliable
# ones first means a failure on a slow / flaky one doesn't strand
# everything else with no chance of running.
_SCRAPERS: list[tuple[str, str]] = [
    ("Odgers Berndtson",   "odgers_scraper.py"),
    # Saxton Bampfylde uses plain httpx against roles.saxbam.com
    # (their listings subdomain). The earlier Playwright approach
    # was solving the wrong problem — we'd been hitting
    # www.saxbam.com/appointments/, which is an empty landing page
    # now. See saxbam_scraper.py docstring + docs/considerations.md
    # for the diagnosis history.
    ("Saxton Bampfylde",   "saxbam_scraper.py"),
    # Peridot Partners uses the pre-filtered taxonomy URL
    # /job-role/board-governors-trustees-members/ — Peridot's own
    # curation is the source of truth, so this scraper does NOT
    # apply the trustee-shape regex as a gate. See
    # peridot_scraper.py top-of-file docstring for why.
    ("Peridot Partners",   "peridot_scraper.py"),
    # Perrett Laver: UK exec-search firm, Board practice on
    # plusportal.perrettlaver.com. Server-rendered listings, low
    # volume but senior roles (chair of NHS trust, university
    # governors, etc.). Added 13 May 2026. Comes after Peridot in
    # the run order — also a fast exec-search scrape so doesn't
    # hold up the slower paginated scrapers (Reach, NCVO) that
    # come after.
    ("Perrett Laver",      "perrett_laver_scraper.py"),
    # GatenbySanderson: big UK public / not-for-profit search firm.
    # One server-rendered page of every live role; board-shaped titles
    # kept (charity trustees and chairs, NHS chairs and NEDs). Added
    # 1 Dec 2026 (16 board roles that day).
    ("GatenbySanderson",   "gatenby_sanderson_scraper.py"),
    # ICAEW Volunteers: charity trustee / treasurer roles for finance
    # candidates. Madgex, so 403 from Fly until SCRAPER_PROXY_URL is
    # set. Added 1 Dec 2026.
    ("ICAEW Volunteers",   "icaew_volunteer_scraper.py"),
    # WorkInCharities: UK charity job board. robots.txt bans its search
    # pages, so we read the sitemap, pick board-looking job URLs (about
    # 110) and read each page's JobPosting record. Added 11 Dec 2026
    # (107 live board roles that day) at Jane Doe's request.
    ("WorkInCharities",    "workincharities_scraper.py"),
    # Prospectus: UK third-sector recruitment firm. WordPress + WP
    # Grid Builder. Uses the `_job_categories=trustees` filter URL
    # (strict superset of `board`). All trustees on page 1. Added
    # 13 May 2026.
    ("Prospectus",         "prospectus_scraper.py"),
    # Eastside People: UK third-sector recruitment specialist with
    # strong trustee/chair focus. Open Vacancies section only;
    # Closed Vacancies (large historical archive) deliberately
    # skipped. Filters by trustee-shape regex. Added 13 May 2026.
    ("Eastside People",    "eastside_scraper.py"),
    # CharityJob: largest UK charity job board. Paginated keyword
    # filter URL (?keywords=trustee) gives ~90-150 trustee roles
    # across 6-10 pages, with our trustee-shape regex layered on
    # top for defence. Small-charity coverage that exec search
    # firms don't reach. Added 13 May 2026.
    ("CharityJob",         "charityjob_scraper.py"),
    # Women on Boards: UK's largest NED + trustee aggregation
    # platform, public vacancy board at nonexecutiveroles.com.
    # Paginated archive (40 per page, ~4 pages, ~140 vacancies
    # total). Filtered down to charity-relevant sectors (NGO/NFP,
    # Education, Health, Social Care, Heritage, Sport, Government,
    # Creative, Housing/Real Estate — covers Housing Associations).
    # Pure private-sector NEDs (Financial Services, Defence, Tech)
    # are dropped. Added 14 May 2026 — single biggest source.
    # Women on Boards: RETIRED 3 Nov 2026. nonexecutiveroles.com now
    # redirects to Nurole's members-only community (etb.nurole.com);
    # there's no public vacancy board left to scrape. See
    # source_status.py.
    # Guardian Jobs: trustee category at jobs.theguardian.com.
    # Madgex Globalpoint platform, server-rendered .lister__item
    # cards. Browser-shaped UA needed (default UA gets 403). Added
    # 14 May 2026, ~18-20 live roles per page.
    ("Guardian Jobs",      "guardian_scraper.py"),
    # Inclusive Boards: diverse-appointments exec-search
    # consultancy. Single page of `.opp-item` anchor cards;
    # closed roles filtered out (the page shows historical
    # listings as "closed" badges). Added 14 May 2026.
    ("Inclusive Boards",   "inclusive_boards_scraper.py"),
    # Starfish Search: UK exec-search firm with Board practice
    # (category id 27 in their job-search filter). Low volume
    # (~10 roles) but senior chair / trustee / NED appointments.
    # Added 14 May 2026.
    ("Starfish Search",    "starfish_scraper.py"),
    # Oxford HR: international development / NGO exec-search
    # firm. Filtered to job-type=voluntary which excludes paid
    # CEO/Director roles server-side. Added 14 May 2026.
    ("Oxford HR",          "oxfordhr_scraper.py"),
    # Charity People: WP Job Manager archive. Most listings are
    # paid hires; trustee-shape filter + open status filter
    # narrows to currently-open trustees. Often 0 on any given
    # day but infrastructure ready. Added 14 May 2026.
    ("Charity People",     "charitypeople_scraper.py"),
    # Campbell Tickell: charity / housing / health board
    # specialist. Visual Composer grid with ACF custom fields;
    # filter by job_type=Non-Executive or trustee-shape title.
    # Added 14 May 2026.
    ("Campbell Tickell",   "campbell_tickell_scraper.py"),
    # UK Sport: aggregates board / NED vacancies from member
    # NGBs (Skateboard GB, EMD UK, etc). Server-rendered
    # .job-search__job cards; trustee-shape regex filter drops
    # paid coaching / operations roles. Added 14 May 2026.
    ("UK Sport",           "uksport_scraper.py"),
    # UK Gov public appointments: central registry of NDPB /
    # ALB / regulator / advisory committee chair / NED / lay
    # member appointments. Tate, NHS trusts, Local Audit Office,
    # etc. Paginated GOV.UK Design System. Status=open filter.
    # Added 14 May 2026 - single biggest new source today.
    ("UK Gov Appointments", "gov_appointments_scraper.py"),
    # Russam: BEM-classed WordPress archive. Filter via the
    # b-card__trustee tag class (Russam's own trustee
    # categorisation). Low volume (1-3 trustees) but senior.
    # Added 14 May 2026.
    ("Russam",             "russam_scraper.py"),
    # VODA: North East England trustee vacancies aggregator.
    # Each opportunity is an inline <p> linking to
    # voda.getvolunteering.co.uk/opportunity/<slug>. Regional
    # depth for any NE-region candidates. Added 14 May 2026.
    ("VODA (North East)",  "voda_scraper.py"),
    # Trustees Unlimited: TU's own current-roles page. Same
    # b-card BEM structure as Russam (related companies).
    # Highest-quality data per role: ISO datetime closing dates,
    # structured charity_name, description preview on cards.
    # Added 14 May 2026.
    ("Trustees Unlimited", "trustees_unlimited_scraper.py"),
    # LinkedIn: anonymous public job search. Multi-keyword query
    # strategy (trustee / chair of trustees / non-executive
    # director / board member) with cross-keyword URL dedup
    # works around the no-pagination-without-login limit. Strict
    # trustee-shape regex filter drops paid roles whose titles
    # mention "board" or "trustee" decoratively. Largest single
    # advertised source by role count (~140 trustee roles).
    # Added 14 May 2026.
    ("LinkedIn",           "linkedin_scraper.py"),
    # Green Park: UK exec-search with CEO/Board/Trustee practice.
    # Their /job-search/ wrapper page iframes loxo.co/green-park
    # (Loxo job-board platform). Scrape iframe URL directly
    # (same pattern as Odgers). Strict trustee-shape filter drops
    # paid CEO/Director hires. Added 14 May 2026.
    ("Green Park",         "green_park_scraper.py"),
    # Charity Job Finder: small UK charity-sector job board on
    # Madgex Globalpoint (same platform as Guardian Jobs).
    # /jobs/trustee/ category, low volume (~3-8 roles) but
    # mostly small-charity listings that don't cross-post to
    # the big boards. Added 14 May 2026.
    ("Charity Job Finder", "charity_job_finder_scraper.py"),
    # Cadence Partners: UK exec-search/advisory firm focused on
    # EDI in leadership. Matador WordPress plugin. Low volume
    # (5-8 total mandates, 1-3 trustee-shape after filter).
    # Added 14 May 2026.
    ("Cadence Partners",   "cadence_partners_scraper.py"),
    # People Beyond Profit: UK charity-sector recruitment firm.
    # Squarespace blog grid. Mostly paid hires; strict trustee-
    # shape filter typically keeps 1-3 of 20 listings. Added
    # 14 May 2026.
    ("People Beyond Profit", "pbp_scraper.py"),
    # UN Jobs (UK): UN-system / international NGO aggregator.
    # Mostly paid UN positions; trustee-shape filter typically
    # keeps 0-3 roles. Infrastructure ready for when a board
    # appointment surfaces. Added 14 May 2026.
    ("UN Jobs (UK)",       "unjobs_scraper.py"),
    # ─── SPA SOURCES (require Playwright) ───────────────────────
    # The three sources below use Playwright to render JS-loaded
    # job cards. Requires `pip install playwright && python -m
    # playwright install chromium` on each environment (local,
    # CI, Fly.io). See docs/deploy.md for the setup. If Playwright
    # isn't installed, these scrapers exit with code 2 and the
    # orchestrator preserves their previous CSVs.
    #
    # Selectors were written without local Playwright verification
    # (the Cowork sandbox blocked the Chromium download). After
    # the first Fly.io run, check exit codes — if 3 (parsed 0
    # cards), open the saved response dump, inspect the rendered
    # structure, and adjust selectors in parse_card / parse_html.
    # MyNewTerm: school governor + trustee SPA. Playwright-rendered.
    # Verified 14 May 2026 — ~12-20 currently-open governor/trustee
    # roles. Covers Brunel Academies Trust (which previously
    # appeared on TU's original list as "Brunel Jobs"). Added
    # 14 May 2026.
    ("MyNewTerm",          "mynewterm_scraper.py"),
    # NHS England Non-Executive Opportunities: every Foundation
    # Trust + ICB Chair / NED appointment. Server-rendered
    # WordPress archive at /non-executive-opportunities/category/
    # public-appointments/, paginated. Complementary to (not
    # overlapping with) gov_appointments_scraper.py which covers
    # NDPB / ALB / regulator appointments. Typically 10-15
    # currently-open senior NHS board roles. Single biggest
    # healthcare-governance source available. Added 27 May 2026.
    ("NHS England NEDs",   "nhs_ned_scraper.py"),
    # ─── Retired sources (kept on disk for revival) ─────────────
    # Both sources investigated 14 May 2026 and found non-viable:
    #
    # times_appointments_scraper.py — appointments.thetimes.com is
    # a general professional job board (Accounting, Banking,
    # Engineering, etc.) with no trustee / charity / NED sector.
    # The closest match (Executive Position Jobs, 542 listings) is
    # mostly paid C-suite hires. Search is also JS form-driven
    # behind a `#search` fragment which would need Playwright form
    # interaction. The scraper file is preserved on disk so it can
    # be re-wired here if a future Times Appointments redesign adds
    # a trustee section.
    #
    # civil_society_scraper.py — jobs.civilsociety.co.uk returns
    # DNS NXDOMAIN (subdomain discontinued). The main
    # www.civilsociety.co.uk repositioned as a charity-sector news
    # / training / governance publication with no jobs board.
    # Scraper file preserved against the chance Civil Society
    # restores a jobs board.
    # ─── Original M0 high-volume job boards ─────────────────────
    # These four are the spine of the matcher — Reach alone
    # contributes ~700 roles. Run last so any per-scraper-timeout
    # issues on the long-tail sources above don't block them.
    ("Reach Volunteering", "reach_scraper.py"),
    ("NCVO Jobs",          "ncvo_scraper.py"),
    ("Third Sector Jobs",  "thirdsector_scraper.py"),
    ("ArtsJobs",           "artsjobs_scraper.py"),
]

_MATCHER_DIR = Path(__file__).resolve().parent

# Per-scraper timeout (seconds). Reach paginates through 80+ pages
# of opportunities and consistently takes 150-180 seconds end to end
# on real networks; the previous 90s ceiling was killing it every
# time and leaving its CSV stale. 300 seconds gives plenty of
# headroom for Reach without letting a genuinely hung scraper
# wedge the whole pipeline indefinitely.
_PER_SCRAPER_TIMEOUT_SEC = 300


RETRY_DELAY_SECONDS = 20


def _worth_retrying(script: str) -> bool:
    """Retry a failed scraper once, unless it's known to be blocked or retired."""
    try:
        from source_status import effective_status
    except ImportError:  # pragma: no cover
        return True
    return script not in effective_status()


def _run_scraper(display_name: str, script: str) -> tuple[bool, str]:
    """Run one scraper script as a subprocess. Returns (ok, message)."""
    script_path = _MATCHER_DIR / script
    if not script_path.exists():
        return False, f"script not found at {script_path}"

    try:
        result = subprocess.run(
            [sys.executable, str(script_path)],
            cwd=_MATCHER_DIR.parent.parent.parent,  # project root
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_PER_SCRAPER_TIMEOUT_SEC,
        )
    except subprocess.TimeoutExpired:
        return False, f"timed out after {_PER_SCRAPER_TIMEOUT_SEC}s"
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"

    if result.returncode != 0:
        # Truncate stderr to keep the wrapper's own output readable.
        tail = (result.stderr or result.stdout or "").strip()[-800:]
        return False, f"exit {result.returncode}\n{tail}"

    return True, "ok"


def _stamp_new_roles(scripts: list[str]) -> None:
    """Record when each role was first seen, for All roles' "Newest" sort
    (role_first_seen.py, 3 Dec 2026). Never stops the refresh."""
    try:
        import csv as _csv

        from role_first_seen import record_all

        outputs = Path(__file__).resolve().parent.parent.parent.parent / "outputs"
        batches = []
        for script in scripts:
            path = outputs / f"{script.removesuffix('_scraper.py')}_trustee_roles.csv"
            if path.exists():
                with path.open(encoding="utf-8") as fh:
                    batches.append((script, list(_csv.DictReader(fh))))
        new = record_all(batches)
        print(f"New roles since last refresh: {new}")
    except Exception as exc:  # noqa: BLE001
        print(f"(couldn't record first-seen times: {exc})")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--candidate",
        default=None,
        help=(
            "Candidate ID. Refresh itself is candidate-agnostic — every "
            "candidate uses the same source CSVs — but the candidate ID "
            "is used to update the per-candidate status file the "
            "frontend polls for the progress bar."
        ),
    )
    args = parser.parse_args()
    candidate_id = args.candidate

    # Total steps shown in the progress bar = number of scrapers.
    # The wrapper that calls this script will append a final
    # "matching" step itself, bumping the total by one when it
    # writes status during match_advertised.
    total_scrapers = len(_SCRAPERS)

    if candidate_id:
        status.mark_started(
            candidate_id,
            status="refreshing",
            stage_label="Starting refresh (every source, every candidate)",
        )
        # Total = the actual number of scrapers (7). Earlier code used
        # `total_scrapers + 1` to leave room for a "matching" step the
        # wrapper appended; after the score-only / refresh-all split
        # the wrapper adds one step per candidate (not just one), so
        # the +1 made the denominator dishonest. The wrapper now
        # bumps `total` to scrapers + N_candidates when it
        # transitions to the matching phase — the bar's denominator
        # jumps slightly there but at least each phase reports the
        # honest count for what's currently happening.
        status.mark_progress(
            candidate_id,
            current=0,
            total=total_scrapers,
            stage_label="Refreshing recruiter websites for every candidate",
        )
        # Mirror to the global status file too. This script is only
        # ever invoked by the global refresh-all wrapper, so global
        # writes are always wanted — without them, the candidates
        # list page's banner shows "Starting refresh" frozen for the
        # whole 30-90s scrape phase because the wrapper doesn't read
        # per-scraper progress until refresh_advertised_sources
        # finishes.
        status.mark_global_started(
            status="refreshing",
            stage_label="Refreshing recruiter websites",
        )
        status.mark_global_progress(
            current=0,
            total=total_scrapers,
            stage_label="Refreshing recruiter websites",
        )

    print("Refreshing advertised source CSVs")
    print("=" * 60)
    started = time.time()

    succeeded: list[str] = []
    failed: list[tuple[str, str]] = []

    for index, (display_name, script) in enumerate(_SCRAPERS, start=1):
        per_started = time.time()
        print(f"  {display_name:<22} ", end="", flush=True)
        if candidate_id:
            status.mark_progress(
                candidate_id,
                current=index - 1,  # before this scraper finishes
                total=total_scrapers,
                current_source=display_name,
                stage_label=f"Refreshing {display_name}",
            )
            # Mirror to global so the home-page banner moves in
            # real time during the scrape phase.
            status.mark_global_progress(
                current=index - 1,
                total=total_scrapers,
                current_source=display_name,
                stage_label=f"Refreshing {display_name}",
            )
        ok, msg = _run_scraper(display_name, script)
        if not ok and _worth_retrying(script):
            # One more go after a short pause: some sites (Russam on
            # 1 Dec 2026) refuse the odd request and are fine a moment
            # later. Known-blocked sources aren't retried.
            print("retrying… ", end="", flush=True)
            time.sleep(RETRY_DELAY_SECONDS)
            ok, msg = _run_scraper(display_name, script)
        source_health.record_attempt(script, ok, msg)
        elapsed = time.time() - per_started
        if ok:
            print(f"OK   ({elapsed:.1f}s)")
            succeeded.append(display_name)
        else:
            print(f"FAIL ({elapsed:.1f}s) — {msg}")
            failed.append((display_name, msg))
        if candidate_id:
            status.mark_progress(
                candidate_id,
                current=index,  # after this scraper finishes
                total=total_scrapers,
                current_source=display_name,
            )
            status.mark_global_progress(
                current=index,
                total=total_scrapers,
                current_source=display_name,
            )

    _stamp_new_roles([script for name, script in _SCRAPERS if name in succeeded])

    total = time.time() - started
    print("=" * 60)
    print(
        f"Refresh done in {total:.1f}s. "
        f"{len(succeeded)} ok, {len(failed)} failed."
    )

    # Always exit 0 even if some scrapers failed — match_advertised
    # should still run with whatever fresh data we managed to get.
    # The failed scrapers' CSVs still exist on disk from the previous
    # successful run (or they're missing entirely, which match_advertised
    # tolerates).
    if failed:
        print()
        print("Failed sources (keeping their previous CSVs):")
        for name, reason in failed:
            print(f"  - {name}: {reason.splitlines()[0][:120]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
