# Trustee Matcher backend — FastAPI on uvicorn.
#
# Single-stage image because pip is fast enough on the slim base and
# psycopg[binary] needs no system libpq (the binary wheel bundles
# everything). If image size becomes an issue we can split into a
# wheel-builder + minimal runtime later — not worth the complexity
# at v1.
#
# The frontend has its own Dockerfile + fly.toml under `frontend/`.
# This file is for the backend Fly app only.

FROM python:3.11-slim

# Sensible Python defaults: don't write .pyc, flush stdout/stderr
# immediately so logs reach Fly's collector in real time.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# --- Dependency layer (changes rarely → great cache hit) ----------
COPY pyproject.toml README.md ./
# setuptools.packages.find points at backend/, so we have to copy
# enough of it for `pip install -e .` to discover the package.
# Copying just backend/app keeps the layer cache stable when only
# tests change.
COPY backend/app ./backend/app
RUN pip install -e .

# --- Source layer (changes often) ---------------------------------
# Alembic config + migrations.
COPY alembic.ini ./
COPY alembic ./alembic

# CCEW ingest script — needed by register_bootstrap.py (#93) which
# auto-populates Postgres from the publicextract JSON on first boot.
# Without this, the bootstrap downloads CCEW successfully but fails
# on `import import_charity_register` → matcher falls back to pandas
# (which also fails because we strip the JSON from the image).
COPY scripts ./scripts

# `outputs/` holds the matches CSV. In production it'll be a Fly
# volume mount (see fly.toml `[mounts]`); creating the directory
# in the image means a fresh deploy without the volume still boots
# without crashing on `path.exists()` checks. The volume mount
# overlays this directory at runtime when present.
RUN mkdir -p outputs

# Charity register data — OSCR (Scottish) + CCNI (Northern Ireland)
# only. Both are small CSVs (~10 MB + ~5 MB) and live on disk for
# filter_charities.py to read directly via pandas.
#
# CCEW (England & Wales) — the big one — is NOT copied here.
# As of task #93 (20 May 2026) CCEW lives in Postgres tables
# populated by `register_bootstrap.py` on first boot. The JSON
# files used to add ~1.1 GB to the image; stripping them brings
# the image from 1.7 GB back down to ~600 MB and frees ~1 GB
# of OS file-cache RAM on the Fly VM.
#
# OSCR (Scotland) + CCNI (Northern Ireland) are no longer copied in
# either (3 Nov 2026). They aren't in git, so a fresh clone couldn't
# build, and the baked copies went stale. `register_refresh.py`
# downloads both on startup and weekly after that. Only the empty
# folders are created here.
RUN mkdir -p data/raw/oscr data/raw/ccni

# Playwright + Chromium for the SPA scrapers (MyNewTerm, Times
# Appointments, Civil Society Jobs). Adds ~250 MB to the image but
# is required for those three sources. Without this layer the SPA
# scrapers exit code 2 ("playwright fetch failed") and the
# orchestrator preserves the previous CSVs — graceful degradation,
# but TU loses those three sources until this is restored.
#
# Install the playwright Python package explicitly here — it lives
# in the `[dev]` extras of pyproject.toml but is needed at runtime
# for the production SPA scrapers, and `pip install -e .` above
# doesn't pull in the dev extras. `--with-deps` then pulls in the
# libc / fontconfig system packages Playwright needs (works on
# Debian/Ubuntu-based images only).
# Pinned (11 Nov 2026): an unpinned install pulled Playwright 1.65,
# whose bundled Node needs libatomic1, which python:3.11-slim lacks, and
# the build failed. libatomic1 is installed too so a future bump works.
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 \
    && rm -rf /var/lib/apt/lists/* \
    && pip install playwright==1.64.1 \
    && python -m playwright install --with-deps chromium

# WORKDIR stays at /app so alembic finds alembic.ini and uvicorn
# uses --app-dir to find the backend package. Keeping a single
# working directory means `release_command = "alembic upgrade head"`
# in fly.toml just works without a `cd` dance.
EXPOSE 8000

# Production should set SESSION_SECURE=true via Fly secrets so the
# session cookie is HTTPS-only.
CMD ["uvicorn", "--app-dir", "backend", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
