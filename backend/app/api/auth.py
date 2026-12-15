"""
Auth API routes.

Endpoints:

    POST   /api/auth/request   { email }              → 202 Accepted
    GET    /api/auth/verify    ?token=...             → 302 redirect + cookie
    POST   /api/auth/logout                           → 204 No Content
    GET    /api/auth/me                               → { email }

The frontend never touches token internals — it just handles the
opaque cookie that Set-Cookie hands it after `/verify`.
"""

from __future__ import annotations

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response, status
from itsdangerous import BadSignature, SignatureExpired
from pydantic import BaseModel, EmailStr
from sqlalchemy.orm import Session

from app.core.auth import (
    check_email_domain,
    make_magic_link_token,
    make_session_token,
    send_magic_link_email,
    verify_magic_link_token,
    verify_session_token,
)
from app.core.auth_guards import (
    is_token_consumed,
    mark_token_consumed,
    record_and_check_request_rate,
)
from app.core.config import settings
from app.db import get_db

router = APIRouter(prefix="/api/auth", tags=["auth"])


# -----------------------------------------------------------
# Request a magic link
# -----------------------------------------------------------

class RequestPayload(BaseModel):
    email: EmailStr


@router.post("/request", status_code=status.HTTP_202_ACCEPTED)
def request_magic_link(payload: RequestPayload, request: Request) -> dict:
    """Send a magic-link email if the address is on an allowed domain.

    Always returns 202 even if the email is rejected, so we don't
    leak which addresses exist or which domain is allowed. The user
    sees "check your inbox" either way.

    Rate limited per email (5/hr) and per source IP (30/hr) to
    prevent an attacker spamming a researcher's inbox or cycling
    through many email addresses from one source. Rate-limited
    requests also return 202 — the response shape stays uniform
    so a probing client can't tell rate-limited from happy-path.
    """
    # Normalise the email once at the boundary. Lower-cases the local
    # part so `Jane.Doe@…` and `jane.doe@…` are the same user
    # everywhere downstream — domain check, token signing, Resend's
    # "you can only send to the account owner" check (which is
    # case-sensitive), and rate-limiter bucketing. Pydantic's EmailStr
    # validates shape but does NOT lowercase.
    email = payload.email.strip().lower()

    domain_check = check_email_domain(email)
    if not domain_check.ok:
        # Quietly drop — don't reveal allowlist details to a probing client.
        return {"status": "ok"}

    # Rate-limit gate. Source IP from the standard X-Forwarded-For
    # chain if present (Fly's edge proxy sets it), else the raw
    # client address. Behind a reverse proxy in prod; direct in dev.
    forwarded = request.headers.get("x-forwarded-for")
    source_ip = (
        forwarded.split(",")[0].strip() if forwarded
        else (request.client.host if request.client else None)
    )
    if not record_and_check_request_rate(email=email, ip=source_ip):
        # Same 202 response — silent drop. Log so ops can spot abuse.
        # No exception raised so a malicious client can't time-side
        # channel us either.
        import logging
        logging.getLogger(__name__).warning(
            "Magic-link request rate limit hit for email=%s ip=%s",
            email,
            source_ip,
        )
        return {"status": "ok"}

    token = make_magic_link_token(email)
    magic_url = f"{settings.app_url}/verify?token={token}"

    try:
        send_magic_link_email(email, magic_url)
    except Exception as exc:
        # Surface a 500 — sending failures are operational issues
        # the frontend should retry, not a user-input problem.
        # Pull the response body if it's an httpx HTTPStatusError so
        # the actual Resend error reaches the caller (the bare class
        # name "HTTPStatusError" is useless on its own).
        detail = f"{type(exc).__name__}: {exc}"
        response = getattr(exc, "response", None)
        if response is not None:
            try:
                detail = f"{detail} — {response.text}"
            except Exception:
                pass
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to send magic link: {detail}",
        ) from exc

    return {"status": "ok"}


# -----------------------------------------------------------
# Verify a magic link → set session cookie
# -----------------------------------------------------------

@router.get("/verify")
def verify_magic_link(
    token: str,
    response: Response,
    db: Session = Depends(get_db),
) -> dict:
    """Consume a magic-link token, set the session cookie, return the user.

    Frontend calls this from the /verify page; on success it redirects
    the researcher to /candidates.

    Replay protection: tokens are HMAC-signed with a 15-min TTL but
    are otherwise reusable. Without this guard, an attacker who
    finds the email link (intercepted, shared inbox) can replay it
    within 15 minutes. We hash the token, record it in
    `consumed_magic_links` on first successful verify, and refuse
    any subsequent verify with the same token.
    """
    try:
        email = verify_magic_link_token(token)
    except SignatureExpired:
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="This sign-in link has expired. Request a new one.",
        ) from None
    except BadSignature:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid sign-in link.",
        ) from None

    # Defence-in-depth: re-check domain in case the allowlist changed
    # between request-time and verify-time.
    domain_check = check_email_domain(email)
    if not domain_check.ok:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=domain_check.reason,
        )

    # One-time-use enforcement. Reject the token if its hash is
    # already in the consumed-links table.
    if is_token_consumed(db, token):
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="This sign-in link has already been used. Request a new one.",
        )

    # Mark the token as consumed BEFORE setting the cookie. If the
    # cookie-set somehow fails downstream, we'd rather over-block
    # (force the user to request a fresh link) than under-block
    # (leave the token replayable).
    mark_token_consumed(db, token)

    session_token = make_session_token(email)
    response.set_cookie(
        key=settings.session_cookie_name,
        value=session_token,
        max_age=settings.session_ttl_days * 86400,
        httponly=True,
        samesite="lax",
        secure=settings.session_secure,
        path="/",
    )
    return {"email": email}


# -----------------------------------------------------------
# Logout
# -----------------------------------------------------------

@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(response: Response) -> None:
    """Clear the session cookie. Returning None lets FastAPI use the
    `response` parameter (which carries our delete_cookie header) for
    the 204."""
    response.delete_cookie(
        key=settings.session_cookie_name,
        path="/",
    )


# -----------------------------------------------------------
# Current user
# -----------------------------------------------------------

@router.get("/me")
def me(tm_session: str | None = Cookie(default=None)) -> dict:
    """Return the email of the currently signed-in researcher, or 401.

    Also surfaces an `is_admin` flag derived from the configured
    `ADMIN_EMAILS` allow-list, so the frontend can show admin-only
    affordances (e.g. the general feedback inbox badge) without
    making a separate probe request. The frontend MUST NOT treat
    this flag as a security boundary — every admin endpoint
    re-checks via `current_admin`. The flag exists only to suppress
    UI noise for non-admins.
    """
    if not tm_session:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not signed in.",
        )

    email = verify_session_token(tm_session)
    if not email:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session expired or invalid.",
        )

    admin_set = {
        part.strip().lower()
        for part in (settings.admin_emails or "").split(",")
        if part.strip()
    }

    return {"email": email, "is_admin": email.lower() in admin_set}
