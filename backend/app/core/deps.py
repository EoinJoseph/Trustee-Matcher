"""
FastAPI dependencies — reusable bits that endpoints declare via the
`Depends(...)` signature. The big one for now: `current_user` reads
the session cookie, validates it, and returns the authenticated
researcher's email — or raises 401.
"""

from __future__ import annotations

from fastapi import Cookie, Depends, HTTPException, status

from app.core.auth import verify_session_token
from app.core.config import settings


def current_user(
    tm_session: str | None = Cookie(default=None),
) -> str:
    """Return the email of the signed-in researcher, or raise 401.

    Use as a FastAPI dependency on any endpoint that requires auth:

        @router.get("/some/protected/endpoint")
        def handler(user: str = Depends(current_user)) -> dict:
            ...

    Cookie name is `tm_session`, configured in app.core.config.
    The function parameter must match the cookie name exactly because
    FastAPI binds them by name.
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

    # Sanity check: cookie name on the request should match the configured
    # cookie name. If `settings.session_cookie_name` ever changes, this
    # silently still works because FastAPI binds the function-param name,
    # not the settings value. Pin it loudly so a misconfiguration doesn't
    # become a confusing 401.
    assert settings.session_cookie_name == "tm_session", (
        "current_user() expects the session cookie to be named tm_session; "
        "update both this dependency and settings.session_cookie_name together."
    )

    return email


def _admin_email_set() -> set[str]:
    """Parse settings.admin_emails (comma-separated) into a normalised
    set. Lower-cased and stripped so casing/whitespace mismatches don't
    silently lock someone out.
    """
    raw = settings.admin_emails or ""
    return {part.strip().lower() for part in raw.split(",") if part.strip()}


def current_admin(user: str = Depends(current_user)) -> str:
    """Variant of `current_user` that also requires the email be in
    settings.admin_emails. Use for endpoints that expose data across
    candidates / users / sessions, like the feedback export.

    Returns the admin's email, or raises 403 if the signed-in user
    isn't on the admin list. 401 still bubbles up from current_user
    if the request has no valid session at all.
    """
    if user.lower() not in _admin_email_set():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin access required for this endpoint.",
        )
    return user
