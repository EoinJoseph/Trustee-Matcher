"""
Application configuration sourced from environment variables.

Single source of truth for env-driven settings — every other module
imports `settings` from here rather than reaching for `os.environ`
directly. Makes testing easy (override the singleton) and means a
missing env var fails loudly at startup instead of mysteriously
mid-request.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

# Load .env from the project root (two parents up from this file:
# backend/app/core/config.py → backend/app/core → backend/app → backend → root)
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent.parent
load_dotenv(_PROJECT_ROOT / ".env")


def _required(name: str) -> str:
    """Read a required env var; raise a clear error if missing."""
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(
            f"Required environment variable {name} is not set. "
            f"Add it to .env in the project root (see .env.example)."
        )
    return value


def _optional(name: str, default: str) -> str:
    """Read an optional env var with a sensible default."""
    return os.environ.get(name) or default


def _default_database_url() -> str:
    """The fallback DATABASE_URL pointing at a SQLite file in the
    project's outputs/ directory.

    Anchored to an absolute path so it works regardless of the
    current working directory uvicorn was launched from (the user
    runs uvicorn from `backend/` not the project root, which would
    otherwise resolve `outputs/` to `backend/outputs/` and fail
    with "unable to open database file").
    """
    db_path = _PROJECT_ROOT / "outputs" / "trustee_matcher.db"
    # SQLAlchemy's SQLite URL format: sqlite:///<absolute-or-relative>.
    # Three slashes + an absolute path = "sqlite:///" + "/abs/path"
    # gives us the four-slash absolute form. as_posix() keeps Windows
    # paths SQLAlchemy-friendly.
    return f"sqlite:///{db_path.as_posix()}"


@dataclass(frozen=True)
class Settings:
    """Application settings, populated from environment variables once at import."""

    # Anthropic — already used by the matcher
    anthropic_api_key: str = field(default_factory=lambda: _required("ANTHROPIC_API_KEY"))

    # Resend — magic-link email delivery
    resend_api_key: str = field(default_factory=lambda: _required("RESEND_API_KEY"))

    # The `from` address Resend uses for outbound magic-link emails.
    # Default points at Resend's onboarding sender so a fresh clone
    # (or a dev machine with an unverified domain) still works end
    # to end — Resend allows that sender to deliver to the account
    # owner's own email address. In production set MAGIC_LINK_FROM
    # to a verified TU sender like:
    #   noreply@trustees-unlimited.co.uk
    # Otherwise Resend's domain check will reject every send the
    # moment the production domain is verified, and the auth flow
    # silently breaks for every researcher who isn't the account
    # owner.
    magic_link_from: str = field(
        default_factory=lambda: _optional(
            "MAGIC_LINK_FROM",
            "Trustee Matcher <onboarding@resend.dev>",
        )
    )

    # Magic-link auth
    #
    # ALLOWED_EMAIL_DOMAIN accepts a single domain or comma-separated list,
    # e.g. "trustees-unlimited.co.uk" or "trustees-unlimited.co.uk,partner-college.example".
    # The list form is useful in dev while Resend domain verification is
    # pending — you can sign in with the email address Resend will deliver
    # to (the account owner's email). In prod this should be the single
    # canonical TU domain.
    allowed_email_domain: str = field(
        default_factory=lambda: _optional("ALLOWED_EMAIL_DOMAIN", "trustees-unlimited.co.uk")
    )
    magic_link_secret: str = field(default_factory=lambda: _required("MAGIC_LINK_SECRET"))
    magic_link_ttl_minutes: int = field(
        default_factory=lambda: int(_optional("MAGIC_LINK_TTL_MINUTES", "15"))
    )

    # URLs
    app_url: str = field(default_factory=lambda: _optional("APP_URL", "http://localhost:3000"))

    # Database — SQLAlchemy URL.
    #
    # Defaults to a local SQLite file under outputs/ for dev, so a
    # fresh clone runs out of the box without needing Postgres set up
    # locally. Fly Postgres will inject DATABASE_URL=postgres://... as
    # a secret in production; SQLAlchemy handles both flavours through
    # the same code path.
    #
    # Note on the postgres scheme: Fly's DATABASE_URL uses the bare
    # `postgres://` scheme, which SQLAlchemy doesn't accept directly —
    # we normalise it to `postgresql+psycopg://` in db/__init__.py
    # rather than asking ops to remember the right form.
    database_url: str = field(
        default_factory=lambda: _optional("DATABASE_URL", _default_database_url())
    )

    # Session cookie
    session_ttl_days: int = field(
        default_factory=lambda: int(_optional("SESSION_TTL_DAYS", "30"))
    )
    session_cookie_name: str = "tm_session"
    session_secure: bool = field(
        # In production set SESSION_SECURE=true to require HTTPS;
        # local dev defaults to false so Set-Cookie works on http://localhost.
        default_factory=lambda: _optional("SESSION_SECURE", "false").lower() == "true"
    )

    # Admin allow-list — comma-separated email addresses with access to
    # /api/admin/* endpoints (currently just feedback export). Distinct
    # from `allowed_email_domain` which gates regular sign-in: an
    # admin must ALSO be a sign-in-allowed user, then is checked
    # against this list. Defaults to Eoin's email so the dev box
    # works out of the box; in production set ADMIN_EMAILS to the
    # comma-separated list of TU operations staff who should have
    # export access.
    admin_emails: str = field(
        default_factory=lambda: _optional("ADMIN_EMAILS", "admin@example.com")
    )


# Module-level singleton — import this directly:
#   from app.core.config import settings
settings = Settings()
