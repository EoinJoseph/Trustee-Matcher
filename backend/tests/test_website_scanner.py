"""
Unit tests for website_scanner — focused on the SSL-retry + HTTP-fallback
logic added 2026-05-01 to rescue charities with broken cert hygiene.

The actual HTTP layer is mocked out via `unittest.mock.patch` rather
than hitting real charity sites, so these tests are fast, deterministic
and offline.
"""

from unittest.mock import patch

from website_scanner import (
    _http_get,
    _http_get_with_fallback,
    _is_ssl_error,
    _validate_hostname,
    fetch_page,
)


class TestIsSslError:
    def test_recognises_classic_ssl_strings(self):
        assert _is_ssl_error("[SSL: CERTIFICATE_VERIFY_FAILED] self-signed")
        assert _is_ssl_error("SSL: TLSV1_ALERT_INTERNAL_ERROR")
        assert _is_ssl_error("certificate has expired")
        assert _is_ssl_error("hostname mismatch in certificate")

    def test_case_insensitive(self):
        assert _is_ssl_error("ssl handshake failed")
        assert _is_ssl_error("CERTIFICATE INVALID")

    def test_non_ssl_errors_not_matched(self):
        assert not _is_ssl_error("timeout")
        assert not _is_ssl_error("connection refused")
        assert not _is_ssl_error("HTTP 404")
        assert not _is_ssl_error("getaddrinfo failed")

    def test_empty_or_none(self):
        assert not _is_ssl_error("")
        assert not _is_ssl_error(None)


class TestValidateHostname:
    def test_normal_hostname_passes(self):
        assert _validate_hostname("www.example.org") is None
        assert _validate_hostname("foo.co.uk") is None
        assert _validate_hostname("a.b.c.d.example.com") is None

    def test_empty_hostname_rejected(self):
        assert _validate_hostname("") == "no hostname"

    def test_whitespace_rejected(self):
        # The pattern that crashed Edinburgh Community Performing Arts —
        # the website field on its CCEW row had a paragraph of text
        # rather than a real URL.
        problem = _validate_hostname("contact us at the church")
        assert problem == "hostname contains whitespace"

    def test_label_over_63_chars_rejected(self):
        # DNS labels max out at 63 chars (RFC 1035). httpx blows up
        # with a UnicodeEncodeError from the IDNA codec on longer ones.
        long_label = "a" * 64
        problem = _validate_hostname(f"{long_label}.example.com")
        assert problem is not None
        assert "too long" in problem

    def test_label_at_63_chars_passes(self):
        # Boundary check — exactly 63 should be fine.
        assert _validate_hostname(f"{'a' * 63}.example.com") is None


class TestHttpGetMalformedUrl:
    def test_paragraph_in_url_short_circuits(self):
        # The original "edinburgh community performing arts" failure:
        # the website field contained text that, after https:// prefixing,
        # parses as a valid-ish URL but its "hostname" is a 100+ char
        # string with spaces. We catch it before httpx can crash.
        result = _http_get("we are based in edinburgh and recruiting now")
        # final_url, status, html, error
        assert result[0] is None  # never made it to a real fetch
        assert result[2] is None  # no html
        assert result[3] is not None
        assert "invalid URL" in result[3]


class TestHttpGetWithFallback:
    def test_first_attempt_succeeds_returns_no_relaxation_flag(self):
        with patch(
            "website_scanner._http_get",
            return_value=("https://example.org", 200, "<html>ok</html>", None),
        ) as mock_get:
            final_url, status, html, error, relaxed = _http_get_with_fallback(
                "https://example.org"
            )
            assert html == "<html>ok</html>"
            assert relaxed is False
            assert mock_get.call_count == 1

    def test_ssl_error_triggers_insecure_retry(self):
        # First call fails with SSL; second (allow_insecure=True) succeeds.
        responses = [
            (None, None, None, "SSL: CERTIFICATE_VERIFY_FAILED"),
            ("https://example.org", 200, "<html>relaxed</html>", None),
        ]
        with patch(
            "website_scanner._http_get",
            side_effect=responses,
        ) as mock_get:
            final_url, status, html, error, relaxed = _http_get_with_fallback(
                "https://example.org"
            )
            assert html == "<html>relaxed</html>"
            assert relaxed is True
            assert mock_get.call_count == 2
            # Second call must have been made with allow_insecure=True.
            assert mock_get.call_args_list[1].kwargs == {"allow_insecure": True}

    def test_non_ssl_error_does_not_relax_security(self):
        # Timeout shouldn't trigger an insecure retry — only SSL-shaped errors do.
        # But it CAN trigger an HTTP fallback attempt if the URL was HTTPS.
        responses = [
            (None, None, None, "timeout"),
            (None, None, None, "timeout"),  # http fallback also times out
        ]
        with patch(
            "website_scanner._http_get",
            side_effect=responses,
        ) as mock_get:
            final_url, status, html, error, relaxed = _http_get_with_fallback(
                "https://example.org"
            )
            assert html is None
            assert relaxed is False  # never succeeded, so not relaxed
            # Second call should be the HTTP fallback (no allow_insecure kwarg).
            for call in mock_get.call_args_list:
                assert call.kwargs.get("allow_insecure", False) is False

    def test_http_fallback_after_ssl_failure(self):
        # SSL fails twice (verified + insecure), HTTP fallback succeeds.
        responses = [
            (None, None, None, "SSL: handshake failed"),
            (None, None, None, "SSL: handshake failed"),
            ("http://example.org", 200, "<html>http only</html>", None),
        ]
        with patch(
            "website_scanner._http_get",
            side_effect=responses,
        ) as mock_get:
            final_url, status, html, error, relaxed = _http_get_with_fallback(
                "https://example.org"
            )
            assert html == "<html>http only</html>"
            assert relaxed is True
            assert mock_get.call_count == 3
            # Last call should have been to http://
            assert mock_get.call_args_list[2].args[0].startswith("http://")

    def test_all_attempts_fail_surfaces_error(self):
        responses = [
            (None, None, None, "SSL: handshake"),
            (None, None, None, "SSL still fails"),
            (None, None, None, "HTTP also dead"),
        ]
        with patch(
            "website_scanner._http_get",
            side_effect=responses,
        ):
            final_url, status, html, error, relaxed = _http_get_with_fallback(
                "https://example.org"
            )
            assert html is None
            assert relaxed is False
            # Latest error is preferred so the user sees the most recent failure.
            assert error is not None


class TestFetchPagePropagatesRelaxedFlag:
    def test_relaxed_flag_makes_it_into_fetch_result(self):
        # Simulate SSL failure then success on relaxed retry.
        responses = [
            (None, None, None, "SSL: CERTIFICATE_VERIFY_FAILED"),
            ("https://example.org", 200, "<html><body>Trustees!</body></html>", None),
        ]
        with patch(
            "website_scanner._http_get",
            side_effect=responses,
        ):
            result = fetch_page("https://example.org")
            assert result.error is None
            assert result.text is not None
            assert "Trustees" in result.text
            assert result.used_relaxed_security is True

    def test_clean_fetch_does_not_set_relaxed(self):
        with patch(
            "website_scanner._http_get",
            return_value=("https://example.org", 200, "<html>fine</html>", None),
        ):
            result = fetch_page("https://example.org")
            assert result.error is None
            assert result.used_relaxed_security is False
