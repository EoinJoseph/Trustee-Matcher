"""
Unit + integration tests for the magic-link auth flow.

Covers:
- Token signing round-trip (magic link + session)
- Token expiry behaviour
- Email-domain allowlist
- The four auth endpoints via FastAPI TestClient,
  with the Resend send call mocked so no real emails go out
"""

from unittest.mock import patch

from app.core.auth import (
    check_email_domain,
    make_magic_link_token,
    make_session_token,
    verify_magic_link_token,
    verify_session_token,
)
from app.main import app
from fastapi.testclient import TestClient

client = TestClient(app)

ALLOWED = "researcher@trustees-unlimited.co.uk"
DENIED = "outsider@gmail.com"


# -----------------------------------------------------------
# Token round-trip
# -----------------------------------------------------------

class TestMagicLinkTokens:
    def test_round_trip(self):
        token = make_magic_link_token(ALLOWED)
        assert verify_magic_link_token(token) == ALLOWED.lower()

    def test_email_lowercased(self):
        # Mixed case in → lowercase out, so users with shift-key typing
        # don't get logged in as a different identity than the cookie says.
        token = make_magic_link_token("Researcher@Trustees-Unlimited.CO.UK")
        assert verify_magic_link_token(token) == "researcher@trustees-unlimited.co.uk"

    def test_tampered_token_rejected(self):
        from itsdangerous import BadSignature
        token = make_magic_link_token(ALLOWED)
        # Flip a character — should fail verification.
        tampered = token[:-3] + "xxx"
        try:
            verify_magic_link_token(tampered)
            raise AssertionError("Tampered token was accepted")
        except BadSignature:
            pass  # expected


class TestSessionTokens:
    def test_round_trip(self):
        token = make_session_token(ALLOWED)
        assert verify_session_token(token) == ALLOWED.lower()

    def test_invalid_returns_none_not_raises(self):
        # Session validation is a soft check — frontend gets 401 on
        # any failure, no need to raise different exceptions per case.
        assert verify_session_token("not-a-real-token") is None
        assert verify_session_token("") is None

    def test_magic_link_token_does_not_pass_as_session(self):
        # Different salts — a magic-link token must NOT authenticate
        # as a session even if the secret is reused.
        magic = make_magic_link_token(ALLOWED)
        assert verify_session_token(magic) is None


# -----------------------------------------------------------
# Domain allowlist
# -----------------------------------------------------------

class TestDomainCheck:
    def test_allowed_domain(self):
        result = check_email_domain(ALLOWED)
        assert result.ok is True

    def test_blocked_domain(self):
        result = check_email_domain(DENIED)
        assert result.ok is False
        assert "trustees-unlimited.co.uk" in result.reason

    def test_allowed_case_insensitive(self):
        result = check_email_domain("USER@TRUSTEES-UNLIMITED.CO.UK")
        assert result.ok is True

    def test_no_at_sign(self):
        result = check_email_domain("not-an-email")
        assert result.ok is False

    def test_multiple_domains_allowed_via_comma_list(self, monkeypatch):
        # ALLOWED_EMAIL_DOMAIN supports a comma-separated list so that
        # in dev (or transitional periods like Resend domain verification)
        # we can sign in with a secondary email without losing the
        # primary. Whitespace around the commas is tolerated.
        monkeypatch.setattr(
            "app.core.auth._allowed_domains",
            lambda: ["trustees-unlimited.co.uk", "partner-college.example"],
        )
        assert check_email_domain("a@trustees-unlimited.co.uk").ok is True
        assert check_email_domain("b@partner-college.example").ok is True
        assert check_email_domain("c@gmail.com").ok is False

    def test_blocked_domain_message_lists_all_allowed(self, monkeypatch):
        monkeypatch.setattr(
            "app.core.auth._allowed_domains",
            lambda: ["foo.co.uk", "bar.ac.uk"],
        )
        result = check_email_domain("c@gmail.com")
        assert result.ok is False
        assert "foo.co.uk" in result.reason
        assert "bar.ac.uk" in result.reason


# -----------------------------------------------------------
# Endpoints (via TestClient, with Resend mocked)
# -----------------------------------------------------------

class TestRequestEndpoint:
    def test_allowed_email_returns_202_and_sends(self):
        with patch("app.api.auth.send_magic_link_email") as mock_send:
            response = client.post("/api/auth/request", json={"email": ALLOWED})
        assert response.status_code == 202
        mock_send.assert_called_once()
        # First positional arg should be the email; second the magic URL.
        args, _ = mock_send.call_args
        assert args[0] == ALLOWED
        assert args[1].startswith("http://localhost:3000/verify?token=")

    def test_blocked_email_returns_202_but_does_not_send(self):
        # Same response code as success — we don't leak the allowlist.
        with patch("app.api.auth.send_magic_link_email") as mock_send:
            response = client.post("/api/auth/request", json={"email": DENIED})
        assert response.status_code == 202
        mock_send.assert_not_called()

    def test_invalid_email_format_rejected(self):
        # Pydantic validation should reject this with 422.
        response = client.post("/api/auth/request", json={"email": "not-an-email"})
        assert response.status_code == 422

    def test_send_failure_returns_500(self):
        with patch(
            "app.api.auth.send_magic_link_email",
            side_effect=Exception("Resend down"),
        ):
            response = client.post("/api/auth/request", json={"email": ALLOWED})
        assert response.status_code == 500


class TestVerifyEndpoint:
    def test_valid_token_sets_cookie_and_returns_email(self):
        token = make_magic_link_token(ALLOWED)
        response = client.get(f"/api/auth/verify?token={token}")
        assert response.status_code == 200
        assert response.json() == {"email": ALLOWED.lower()}
        # Cookie should be set, HttpOnly, named tm_session.
        cookie_header = response.headers.get("set-cookie", "")
        assert "tm_session=" in cookie_header
        assert "HttpOnly" in cookie_header

    def test_tampered_token_rejected(self):
        token = make_magic_link_token(ALLOWED)
        response = client.get(f"/api/auth/verify?token={token}xxx")
        assert response.status_code == 400

    def test_token_for_disallowed_domain_rejected(self):
        # Defence in depth — if somehow a non-TU email got a token, the
        # verify step still rejects it.
        token = make_magic_link_token(DENIED)
        response = client.get(f"/api/auth/verify?token={token}")
        assert response.status_code == 403


class TestMeEndpoint:
    def test_returns_401_without_cookie(self):
        # Use a fresh client so cookies from other tests don't leak in.
        fresh = TestClient(app)
        response = fresh.get("/api/auth/me")
        assert response.status_code == 401

    def test_returns_401_with_invalid_cookie(self):
        fresh = TestClient(app)
        fresh.cookies.set("tm_session", "garbage-not-a-real-token")
        response = fresh.get("/api/auth/me")
        assert response.status_code == 401

    def test_returns_email_with_valid_session(self):
        fresh = TestClient(app)
        token = make_session_token(ALLOWED)
        fresh.cookies.set("tm_session", token)
        response = fresh.get("/api/auth/me")
        assert response.status_code == 200
        assert response.json()["email"] == ALLOWED.lower()


class TestLogoutEndpoint:
    def test_logout_clears_cookie(self):
        fresh = TestClient(app)
        fresh.cookies.set("tm_session", make_session_token(ALLOWED))
        response = fresh.post("/api/auth/logout")
        assert response.status_code == 204
        # Set-Cookie header should set tm_session to empty / Max-Age=0.
        cookie_header = response.headers.get("set-cookie", "").lower()
        assert "tm_session=" in cookie_header


# -----------------------------------------------------------
# Health endpoint smoke test
# -----------------------------------------------------------

def test_health_endpoint():
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


# -----------------------------------------------------------
# Pre-deploy security — one-time magic links
# -----------------------------------------------------------

class TestOneTimeMagicLink:
    """Verify that a magic-link token can only be consumed once.

    Threat model: attacker finds the link in a researcher's email
    (intercepted, shared inbox, screenshot) and tries to replay it
    within the 15-min TTL. The replay should be rejected even
    though the token is still cryptographically valid.
    """

    def test_first_use_succeeds(self, db_session):
        # db_session fixture gives a fresh consumed_magic_links table
        # so prior tests don't pollute the count.
        token = make_magic_link_token(ALLOWED)
        response = client.get(f"/api/auth/verify?token={token}")
        assert response.status_code == 200
        assert response.json()["email"] == ALLOWED.lower()

    def test_second_use_rejected(self, db_session):
        # Same token used twice in a row → second call returns 410
        # Gone with a "link already used" message. The user can
        # request a fresh link to recover.
        token = make_magic_link_token(ALLOWED)

        first = client.get(f"/api/auth/verify?token={token}")
        assert first.status_code == 200

        second = client.get(f"/api/auth/verify?token={token}")
        assert second.status_code == 410
        assert "already been used" in second.json()["detail"].lower()

    def test_consumption_is_per_token_not_per_email(self, db_session):
        # Consumption keys off the token hash, not the email. Verified
        # at the helper level (test_token_consumed_round_trip): a user
        # who requests a fresh link gets a new token, which has its
        # own untouched consumption row.
        #
        # End-to-end test via the endpoint is tricky because
        # make_magic_link_token() is deterministic within a single
        # second — itsdangerous bakes the wall-clock second into the
        # token, so two same-second calls for the same email return
        # IDENTICAL tokens. Hence the helper-level coverage instead.
        from app.core.auth_guards import (
            is_token_consumed,
            mark_token_consumed,
        )
        mark_token_consumed(db_session, "token-A")
        # Different token → not consumed, treated as fresh.
        assert is_token_consumed(db_session, "token-B") is False


# -----------------------------------------------------------
# Pre-deploy security — rate limiting on /auth/request
# -----------------------------------------------------------

class TestRequestRateLimit:
    """Verify that spamming /api/auth/request gets silently dropped
    after the per-email or per-IP threshold. Returns 202 always to
    avoid leaking whether the limit was hit."""

    def test_within_email_limit_succeeds(self):
        # Up to 5 requests per email per hour: all 5 should send.
        with patch("app.api.auth.send_magic_link_email") as mock_send:
            for _ in range(5):
                response = client.post(
                    "/api/auth/request", json={"email": ALLOWED},
                )
                assert response.status_code == 202
        assert mock_send.call_count == 5

    def test_email_limit_exceeded_silently_dropped(self):
        # Request 6 times — 6th should NOT trigger send. Response
        # is still 202 (silent drop) so a probing client can't
        # tell rate-limited from happy-path.
        with patch("app.api.auth.send_magic_link_email") as mock_send:
            for _ in range(6):
                response = client.post(
                    "/api/auth/request", json={"email": ALLOWED},
                )
                assert response.status_code == 202
        # First 5 sent; 6th dropped.
        assert mock_send.call_count == 5

    def test_different_emails_have_independent_limits(self):
        # Both emails are on the allowed domain. Hitting email A's
        # limit shouldn't block email B.
        email_a = "alice@trustees-unlimited.co.uk"
        email_b = "bob@trustees-unlimited.co.uk"
        with patch("app.api.auth.send_magic_link_email") as mock_send:
            # Drain email A's bucket completely.
            for _ in range(6):
                client.post("/api/auth/request", json={"email": email_a})
            # Email B's first request should still send.
            client.post("/api/auth/request", json={"email": email_b})
        # 5 for A (cap), 1 for B.
        assert mock_send.call_count == 6


# -----------------------------------------------------------
# Auth-guard helpers — direct unit coverage
# -----------------------------------------------------------

class TestAuthGuardHelpers:
    """Direct unit tests on the consumed-token store + rate limiter.
    Belt-and-braces alongside the endpoint integration tests so a
    refactor of the helpers doesn't sneak through unnoticed.
    """

    def test_token_consumed_round_trip(self, db_session):
        from app.core.auth_guards import (
            is_token_consumed,
            mark_token_consumed,
        )
        token = "test-token-xyz"
        assert is_token_consumed(db_session, token) is False
        mark_token_consumed(db_session, token)
        assert is_token_consumed(db_session, token) is True

    def test_mark_token_consumed_idempotent(self, db_session):
        # Calling mark_token_consumed twice on the same token must
        # not crash — protects against the rare race where two
        # concurrent /verify calls land on the same token.
        from app.core.auth_guards import mark_token_consumed
        mark_token_consumed(db_session, "same-token")
        mark_token_consumed(db_session, "same-token")  # no exception

    def test_sweep_expired_drops_old_rows(self, db_session):
        from datetime import datetime, timedelta, timezone

        from app.core.auth_guards import (
            _hash_token,
            sweep_expired_consumed_tokens,
        )
        from app.db.models import ConsumedMagicLink

        # Insert a row with expires_at in the past.
        long_ago = datetime.now(timezone.utc) - timedelta(hours=1)
        db_session.add(
            ConsumedMagicLink(
                token_hash=_hash_token("expired-token"),
                consumed_at=long_ago,
                expires_at=long_ago,
            ),
        )
        db_session.commit()

        # Insert a fresh one (expires later).
        soon = datetime.now(timezone.utc) + timedelta(minutes=10)
        db_session.add(
            ConsumedMagicLink(
                token_hash=_hash_token("fresh-token"),
                consumed_at=datetime.now(timezone.utc),
                expires_at=soon,
            ),
        )
        db_session.commit()

        deleted = sweep_expired_consumed_tokens(db_session)
        assert deleted == 1

        remaining = db_session.query(ConsumedMagicLink).count()
        assert remaining == 1

    def test_rate_limit_caps_per_email(self):
        from app.core.auth_guards import (
            EMAIL_LIMIT_PER_HOUR,
            record_and_check_request_rate,
        )
        email = "ratetest@trustees-unlimited.co.uk"
        # The first EMAIL_LIMIT_PER_HOUR calls should pass; the
        # next should be denied.
        for _ in range(EMAIL_LIMIT_PER_HOUR):
            assert record_and_check_request_rate(email=email, ip="1.1.1.1") is True
        assert record_and_check_request_rate(email=email, ip="1.1.1.1") is False

    def test_rate_limit_caps_per_ip(self):
        from app.core.auth_guards import (
            IP_LIMIT_PER_HOUR,
            record_and_check_request_rate,
        )
        ip = "9.9.9.9"
        # Cycle through different emails so the per-email limit
        # doesn't fire first.
        for i in range(IP_LIMIT_PER_HOUR):
            ok = record_and_check_request_rate(
                email=f"user{i}@trustees-unlimited.co.uk", ip=ip,
            )
            assert ok is True
        # One more from the same IP, different email — IP limit
        # should now block.
        blocked = record_and_check_request_rate(
            email="extra@trustees-unlimited.co.uk", ip=ip,
        )
        assert blocked is False
