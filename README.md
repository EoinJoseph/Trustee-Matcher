# Trustee Matcher

An AI-assisted research tool that finds charity trustee roles for board
candidates. Built by **Eoin Joseph** for
Trustees Unlimited, a UK
trustee-recruitment firm, and used every day by its research team.

> This is a public showcase copy of a private, production codebase,
> published with the client's permission. Candidate names and personal
> details have been replaced with invented ones, and internal documents
> are left out. All screenshots use made-up data.

![Candidate page with ranked matches](docs/images/candidate.png)

## The problem

Trustees Unlimited's researchers spent **8 to 12 hours per candidate**
searching by hand for trustee roles that fit: the right cause, the
right skills gap, the right place, still open. Roles are scattered
across dozens of job boards and executive-search firms. Trustees
Unlimited estimates that most trustee vacancies are never advertised
at all, and those can only be found on charities' own websites.

## What it does

For each candidate, the researcher writes a brief (causes, skills,
where they'll travel, anything to avoid). The tool then returns two
ranked lists:

- **Recruiter websites:** open trustee roles collected every morning
  from **33 job boards and search firms**, each one read in full and
  scored 0 to 10 against the brief, with a plain-English reason.
- **Charity websites:** UK charities from the three official charity
  registers whose own websites show real evidence of a trustee vacancy.

Researchers shortlist, give thumbs up or down (which feeds a test bench,
below), and copy the shortlist to send to the candidate.

| | |
|---|---|
| ![Home dashboard](docs/images/home.png) | ![All roles search](docs/images/all-roles.png) |
| **Home:** candidates, data freshness, organisations | **All roles:** every collected role, with live-count filters for cause, skills, region and pay |
| ![Match scores on All roles](docs/images/match-scores.png) | ![UK map of roles](docs/images/map.png) |
| **Match scores:** pick a candidate and see their score beside every role | **Map:** where the roles are, following the filters; click a place to list them |

A two-minute narrated tour is in
[`frontend/public/tour/trustee-matcher-tour.mp4`](frontend/public/tour/trustee-matcher-tour.mp4).

## How it works

```
 33 scrapers ──► source CSVs ──► hard filters ──► read full advert ──► Claude scores 0-10 ──► ranked matches
 (05:00 daily)   (health-checked) (closing date,   (role page, role     (shared rubric,          (Postgres, per
                                   excluded titles, pack PDFs, cached)   cached by brief +        researcher)
                                   geography)                             content + model)
```

**Scoring with Claude.** Each role is scored by Claude Sonnet against
the brief, using one shared set of rules
([`prompt_rules.py`](backend/app/matcher/prompt_rules.py)): a cause
mismatch caps the score at 5, a skill the board needs that the
candidate lacks caps it at 4, in-person meetings somewhere the
candidate didn't name cap it at 3, and the candidate's strict criteria
force 0. A 9 or 10 needs everything to line up. Scores are cached by
brief, role content, rubric version and model, so a change to the rules
re-scores everything and nothing else does.

**A test bench for the AI.** Every time the researcher flags a wrong
match, it becomes a known-answer case in
[`eval_bench/cases.json`](backend/app/matcher/eval_bench/cases.json).
`run.py` replays them against the live prompt and model and fails if
any case regresses, so prompt changes are tested like code.

**Reading the whole advert.** Most job boards only show a teaser. For
short listings the matcher opens the role's own page and up to two
role-pack or charity links (PDFs too), fills in a missing closing date,
and caches the text for 14 days
([`advert_reader.py`](backend/app/matcher/advert_reader.py)).

**Scrapers that stay polite and honest about failure.** Each source has
its own parser with saved-page tests. Robots rules are respected: one
site bans search pages, so its scraper reads the sitemap and each job
page's schema.org `JobPosting` record instead
([`workincharities_scraper.py`](backend/app/matcher/workincharities_scraper.py)).
Every run's outcome goes into a health file; a failed scraper keeps its
last good data, is retried once, and is dropped by the matcher after 14
days so dead sources can't linger. The Sources page shows all of this.

**Cost controls.** Every API call is logged with its cost per
candidate and researcher. Candidates nobody has opened for 7 days stop
being re-scored, and are archived after 14 with a clear notice, so
spend follows real use.

**A UK map with no map service.** The coastline is pre-projected from
Natural Earth into one SVG path, and role locations are matched against
a bundled list of about 5,600 UK places
([`role_places.py`](backend/app/matcher/role_places.py)). No tiles, no
API keys, no data leaving the app.

**Per-researcher workspaces.** Each researcher sees only their own
organisations and candidates; admins see everything. Every check goes
through one module ([`ownership.py`](backend/app/core/ownership.py)),
and someone else's item reads as 404, not 403.

## Stack

| Part | Built with |
|---|---|
| Frontend | Next.js 15, React, TypeScript, Tailwind |
| Backend | Python, FastAPI, SQLAlchemy, Alembic |
| Database | PostgreSQL (with the full England and Wales charity register loaded) |
| AI | Anthropic Claude (Sonnet for scoring, Haiku for keyword expansion) |
| Hosting | Fly.io, London region (for UK data residency) |
| Sign-in | Passwordless magic links, domain allow-list |
| Tests | pytest (about 590 tests), ruff, tsc, run in CI on every push |
| Tour video | Playwright and ffmpeg, voiced with Kokoro (open-source TTS) |

## Repository layout

```
backend/app/api/        FastAPI routers (candidates, matches, roles, admin...)
backend/app/core/       config, auth, ownership, activity tracking
backend/app/db/         models and seed data (invented candidates)
backend/app/matcher/    scrapers, filters, Claude evaluators, test bench
backend/tests/          pytest suite with saved-page fixtures
frontend/app/           Next.js pages (home, candidates, all roles, sources)
frontend/components/    UI components, including the map
frontend/tour/          the scripted, narrated product tour
alembic/                database migrations
```

## Running it

This repo is for reading. Running it needs an Anthropic API key, a
Resend key for sign-in emails and a Postgres database (see
`.env.example`); the tests run without any of them:

```
pip install -r requirements.txt
pytest -q backend/tests
```

---

Copyright Eoin Joseph and Trustees Unlimited. Published for viewing
only; see [LICENSE](LICENSE).
