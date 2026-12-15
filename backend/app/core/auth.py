"""
Magic-link auth — token signing, email delivery, session management.

The flow:

1. Researcher POSTs `/api/auth/request` with their email.
2. Backend verifies the email domain matches `settings.allowed_email_domain`,
   generates a signed token (15-min TTL by default), and emails it via
   Resend.
3. Researcher clicks the link → frontend calls
   `GET /api/auth/verify?token=...` → backend validates the token, sets
   a session cookie, returns the user.
4. Subsequent requests carry the cookie. `current_user` dependency reads
   the cookie, validates, returns the User.

Security properties:

- Tokens are signed with HMAC-SHA256 via itsdangerous; tampering is
  detected; expiry is enforced.
- Session cookies are HttpOnly + SameSite=Lax. Set Secure=true in
  production via SESSION_SECURE=true env var.
- Email domain allowlist prevents anyone outside TU from logging in
  even if they guess a colleague's email.
"""

from __future__ import annotations

from dataclasses import dataclass

import httpx
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from .config import settings

# -----------------------------------------------------------
# Token signing
# -----------------------------------------------------------

# Two separate serializers so a magic-link token can never accidentally
# pass as a session token or vice versa, even if the secret is reused.
_MAGIC_LINK_SALT = "magic-link-v1"
_SESSION_SALT = "session-v1"

_magic_signer = URLSafeTimedSerializer(settings.magic_link_secret, salt=_MAGIC_LINK_SALT)
_session_signer = URLSafeTimedSerializer(settings.magic_link_secret, salt=_SESSION_SALT)


def make_magic_link_token(email: str) -> str:
    """Sign a magic-link token containing the requester's email.

    The token expires after `settings.magic_link_ttl_minutes` minutes
    when verified — see `verify_magic_link_token`.
    """
    return _magic_signer.dumps({"email": email.lower()})


def verify_magic_link_token(token: str) -> str:
    """Validate a magic-link token and return the contained email.

    Raises:
        SignatureExpired: token was valid but past its TTL.
        BadSignature:     token was tampered with or never valid.
    """
    payload = _magic_signer.loads(
        token,
        max_age=settings.magic_link_ttl_minutes * 60,
    )
    return payload["email"]


def make_session_token(email: str) -> str:
    """Sign a session token after a successful magic-link verification."""
    return _session_signer.dumps({"email": email.lower()})


def verify_session_token(token: str) -> str | None:
    """Validate a session token. Returns the email on success, None on
    any failure (expired, tampered, malformed). Sessions are best
    treated as a soft authority — frontend gets a 401 → re-login.
    """
    try:
        payload = _session_signer.loads(
            token,
            max_age=settings.session_ttl_days * 86400,
        )
        return payload["email"]
    except (BadSignature, SignatureExpired):
        return None


# -----------------------------------------------------------
# Email-domain allowlist
# -----------------------------------------------------------

@dataclass(frozen=True)
class DomainCheckResult:
    ok: bool
    reason: str = ""


def _allowed_domains() -> list[str]:
    """Parse settings.allowed_email_domain into a normalised list.

    Accepts either a single domain ("foo.co.uk") or a comma-separated
    list ("foo.co.uk, bar.ac.uk"). Whitespace and case are stripped.
    """
    return [
        d.strip().lower()
        for d in settings.allowed_email_domain.split(",")
        if d.strip()
    ]


def check_email_domain(email: str) -> DomainCheckResult:
    """Verify the email belongs to an allowed domain.

    Returns a structured result rather than raising so the caller can
    decide whether to log, return a friendly error, or rate-limit.
    """
    if "@" not in email:
        return DomainCheckResult(False, "not a valid email address")

    domain = email.split("@", 1)[1].strip().lower()
    allowed = _allowed_domains()
    if domain not in allowed:
        pretty = " or ".join(allowed) if allowed else "(none configured)"
        return DomainCheckResult(
            False,
            f"only {pretty} emails are allowed",
        )

    return DomainCheckResult(True)


# -----------------------------------------------------------
# Resend email delivery
# -----------------------------------------------------------

RESEND_API_URL = "https://api.resend.com/emails"


def send_magic_link_email(email: str, magic_link_url: str) -> None:
    """Send the magic-link email via Resend's HTTP API.

    Kept deliberately small — uses httpx directly rather than the
    `resend` Python SDK to avoid pulling in another dependency for
    one HTTP POST.

    Raises httpx.HTTPStatusError on a non-2xx response so the caller
    can surface a friendly error to the user.
    """
    body = (
        f"Click the link below to sign in to the Trustee Matcher.\n\n"
        f"{magic_link_url}\n\n"
        f"This link expires in {settings.magic_link_ttl_minutes} minutes. "
        f"If you didn't request this, you can safely ignore the email.\n\n"
        f"— Trustees Unlimited"
    )

    response = httpx.post(
        RESEND_API_URL,
        headers={
            "Authorization": f"Bearer {settings.resend_api_key}",
            "Content-Type": "application/json",
        },
        json={
            # `from` comes from settings.magic_link_from (env-var
            # MAGIC_LINK_FROM). Dev defaults to Resend's onboarding
            # sender, prod must override to a verified TU sender —
            # see config.py for the rationale. The previous version
            # was a hardcoded literal, which made the dev→prod swap
            # easy to forget on deploy day and would silently break
            # the auth flow for every researcher other than the
            # Resend account owner.
            "from": settings.magic_link_from,
            "to": [email],
            "subject": "Sign in to Trustee Matcher",
            "text": body,
        },
        timeout=10.0,
    )
    response.raise_for_status()
