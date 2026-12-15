"""
Generic Playwright-based fetcher for JavaScript-rendered (SPA)
job boards.

Why this helper exists:
    Three of TU's original advertised sources are SPAs:
    MyNewTerm (school governors), Times Appointments, and Civil
    Society Jobs. Their HTML shell from a plain httpx GET has
    no role data — content is fetched client-side via JavaScript
    after the page loads.

    Rather than each SPA scraper rolling its own Playwright
    boilerplate, this module exposes a single `fetch_rendered_html`
    function. Callers pass a URL and a CSS selector to wait for;
    we launch headless Chromium, navigate, wait for the selector,
    return the fully-rendered HTML for BeautifulSoup parsing.

Install (one-time setup per environment):
    pip install playwright
    python -m playwright install chromium

For Fly.io deploy, the Dockerfile needs to run `playwright install
chromium --with-deps` so the binary + its libc deps are in the
image. See docs/deploy.md for the full block.

Graceful degradation:
    If `playwright` isn't installed (e.g. on a fresh clone before
    `pip install -e ".[dev]"` is run), `fetch_rendered_html` raises
    a `PlaywrightUnavailable` exception with a clear remediation
    message. Scrapers catch this and exit code 2, preserving the
    previous CSV — same contract as a network-failure.

Memory note:
    Each fetch boots a Chromium process (~200-500 MB RAM). On
    Fly.io's 1 GB machine we run scrapers sequentially in the
    global refresh, so this is fine. Do NOT call this helper in
    parallel — the orchestrator runs sources one at a time.
"""

from __future__ import annotations

from typing import Optional


class PlaywrightUnavailable(RuntimeError):
    """Raised when the playwright package is not installed.

    Scrapers that depend on this helper should catch this and
    exit with code 2 (treating it as a fetch failure so the
    previous CSV is preserved by the orchestrator).
    """


DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)


def fetch_rendered_html(
    url: str,
    *,
    wait_for_selector: Optional[str] = None,
    wait_for_ms: int = 3000,
    timeout_ms: int = 30000,
    user_agent: str = DEFAULT_USER_AGENT,
) -> tuple[Optional[str], Optional[str]]:
    """Fetch a URL with a headless Chromium browser and return the
    fully-rendered HTML.

    Args:
        url: The URL to fetch.
        wait_for_selector: If provided, wait until at least one
            element matching this CSS selector is present in the
            DOM before returning. Falls back to `wait_for_ms` if
            the selector never appears.
        wait_for_ms: Time to wait after navigation (or after the
            selector appears) for additional JS to settle. Default
            3 seconds, which covers most SPA "load more cards
            async" patterns.
        timeout_ms: Hard ceiling on navigation + selector wait
            combined. Default 30s.
        user_agent: Browser UA string. Default mimics Chrome on
            macOS; SPAs are usually tolerant of any browser-shape
            UA.

    Returns:
        Tuple of `(html, error)`. On success, `html` is the
        rendered HTML and `error` is None. On failure, `html` is
        None and `error` is a human-readable reason. Same shape
        as `website_scanner._http_get` so call sites can handle
        both uniformly.

    Raises:
        PlaywrightUnavailable: if the playwright package can't be
            imported. Treat this as a fetch failure in scrapers.
    """
    try:
        from playwright.sync_api import TimeoutError as PWTimeout
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise PlaywrightUnavailable(
            "playwright package is not installed. Install with:\n"
            "    pip install playwright\n"
            "    python -m playwright install chromium\n"
            f"Underlying error: {exc}"
        ) from exc

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                context = browser.new_context(user_agent=user_agent)
                page = context.new_page()
                page.goto(url, timeout=timeout_ms, wait_until="domcontentloaded")
                if wait_for_selector:
                    try:
                        page.wait_for_selector(
                            wait_for_selector,
                            timeout=max(1000, timeout_ms // 2),
                        )
                    except PWTimeout:
                        # Selector never appeared — could mean
                        # "no results" (empty SPA state) or
                        # "selector wrong / page changed".
                        # Fall through to the wait_for_ms +
                        # return whatever HTML we have; the
                        # caller's parse_html() decides if it's
                        # empty-data or broken-parser.
                        pass
                # Give async content fetches a moment to settle.
                page.wait_for_timeout(wait_for_ms)
                html = page.content()
                return html, None
            finally:
                browser.close()
    except Exception as exc:  # noqa: BLE001
        # Catch-all for browser launch failures, navigation
        # errors, etc. The traceback isn't useful to scraper
        # callers; the message is.
        return None, f"playwright fetch failed: {type(exc).__name__}: {exc}"
