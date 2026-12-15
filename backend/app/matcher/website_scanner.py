"""
Fetches a charity website (homepage + likely-relevant subpages) and
extracts readable text content.

Used by the matcher orchestrator (src/match_charities.py — coming next)
to gather page text from shortlisted charities, which Claude then
evaluates for evidence of an open trustee role.

For Milestone 0 this handles:

- Fetch the homepage with a sensible timeout and identifying user-agent.
- Coerce schemeless URLs from the Charity Commission ("www.foo.org" →
  "https://www.foo.org").
- Discover likely-relevant subpages (trustees, governance, vacancies,
  about, get-involved, etc.) by scoring outgoing links on the homepage.
- Strip HTML to visible text, removing nav/script/style noise so we
  don't pay Claude tokens for menu items and footers.
- Surface fetch errors (timeout, dead site, HTTP 4xx/5xx) as structured
  results rather than crashing the run, so a single broken site doesn't
  derail a sweep over hundreds of charities.

Run as a script to test on a single URL:

    python src\\website_scanner.py www.example.org
"""

import os
import sys
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urldefrag, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

# Identifying user-agent. Sites that filter out generic Python clients
# usually allow named bots, and being identifiable means a site owner who
# spots us in their logs can email us if there's an issue.
USER_AGENT = (
    "TrusteesUnlimitedMatcher/0.1 "
    "(+contact@trustees-unlimited.example; trustee role discovery)"
)
TIMEOUT_SECONDS = 15.0

# Error fragments that indicate an SSL / TLS handshake problem on the
# charity's side (expired cert, self-signed cert, hostname mismatch,
# old TLS configuration). These are very common on small-charity
# websites which often run on hand-rolled hosting where the cert isn't
# rotated. We retry these once with verify=False.
#
# Security trade-off: relaxing verification means a downstream MITM
# attacker could serve us false content for that charity. Acceptable
# here because (a) we don't send credentials, (b) the page text is
# treated as untrusted input regardless of source (Claude reads it
# defensively), and (c) the alternative is silently dropping ~50
# legitimate charities per sweep. Documented in
# `docs/considerations.md` → "Operational" / "Charity SSL hygiene".
_SSL_ERROR_FRAGMENTS = (
    "ssl",
    "certificate",
    "tlsv1",
    "tls handshake",
    "self-signed",
    "self signed",
    "hostname mismatch",
    "certificate_verify_failed",
)


def _is_ssl_error(error: Optional[str]) -> bool:
    """True if an error message looks like an SSL/TLS handshake issue."""
    if not error:
        return False
    e = error.lower()
    return any(fragment in e for fragment in _SSL_ERROR_FRAGMENTS)


@dataclass
class FetchResult:
    """The outcome of fetching a single charity URL."""

    url: str                       # the URL we tried (post-scheme-coercion)
    final_url: Optional[str]       # after redirects, if any
    status_code: Optional[int]     # HTTP status code if we got one back
    text: Optional[str]            # extracted readable text, if successful
    error: Optional[str]           # human-readable error reason if not
    used_relaxed_security: bool = False
    # ↑ True if we had to relax SSL verification or fall back to HTTP
    # to fetch the content. Lets the matcher surface "scanned but with
    # broken-cert charity" as a transparency signal — researcher can
    # see which charity sites have hygiene issues.


# Keywords whose presence in a link's URL path or visible text suggests
# the page is likely to mention trustee recruitment. The matcher uses
# these to pick which subpages of a charity site to fetch beyond the
# homepage. Order matters only for tie-breaks — scoring is by count of
# any keywords matched in path + link text.
RELEVANCE_KEYWORDS = (
    "trustee", "trustees",
    "vacancy", "vacancies", "vacanc",
    "recruit", "recruitment", "recruiting",
    "join us", "join our", "join the",
    "governance", "board", "boards",
    "volunteer", "volunteers", "volunteering",
    "about us", "about", "our team", "our people",
    "get involved", "involvement",
    "jobs", "careers",
    "support us", "work with us",
    "opportunities",
)

# Cap on how many subpages we'll fetch per charity. Five is enough to
# cover the typical /trustees + /about + /vacancies + /get-involved
# spread without ballooning per-charity request count.
DEFAULT_MAX_SUBPAGES = 5


# Maximum length of a single DNS label (the bit between dots in a
# hostname). Anything longer makes httpx blow up with an opaque
# UnicodeEncodeError from the IDNA codec. Some Charity Commission
# rows have wrapped paragraphs of text in the website column rather
# than a real URL, which sails past our scheme coercion and only
# fails deep inside httpx.
_MAX_DNS_LABEL = 63


def _validate_hostname(host: str) -> Optional[str]:
    """Return None if the hostname looks like a real domain, otherwise
    a short reason string.

    We just check for the issues that crash httpx:
    - empty hostname
    - whitespace inside (which means the URL field had a paragraph
      not a URL)
    - any single label > 63 chars (the IDNA limit; longer labels
      raise UnicodeEncodeError from the codec)
    """
    if not host:
        return "no hostname"
    if any(ch.isspace() for ch in host):
        return "hostname contains whitespace"
    for label in host.split("."):
        if len(label) > _MAX_DNS_LABEL:
            return f"hostname label too long ({len(label)} chars)"
    return None


# Residential proxy for sites that refuse cloud-server IPs (Madgex job
# boards such as Guardian Jobs and ICAEW Volunteers, Cloudflare sites).
# Off until SCRAPER_PROXY_URL is set (e.g. http://user:pass@host:port
# from a provider like Bright Data). Only hosts in PROXY_HOSTS (or
# SCRAPER_PROXY_HOSTS, comma-separated) go through it; charity websites
# and everything else are fetched directly as before. 1 Dec 2026.
DEFAULT_PROXY_HOSTS = (
    "jobs.theguardian.com",
    "www.charityjobfinder.co.uk",
    "charityjobfinder.co.uk",
    "unjobs.org",
    "uk.indeed.com",
    "volunteer.icaew.com",
)


def proxy_for(url: str) -> Optional[str]:
    """The proxy URL to use for this request, or None to go direct."""
    proxy = os.environ.get("SCRAPER_PROXY_URL", "").strip()
    if not proxy:
        return None
    hosts_env = os.environ.get("SCRAPER_PROXY_HOSTS", "").strip()
    hosts = [h.strip().lower() for h in hosts_env.split(",") if h.strip()] or list(DEFAULT_PROXY_HOSTS)
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return None
    return proxy if host in hosts else None


def _http_get(
    url: str,
    *,
    allow_insecure: bool = False,
    user_agent: Optional[str] = None,
    extra_headers: Optional[dict] = None,
) -> tuple[Optional[str], Optional[int], Optional[str], Optional[str]]:
    """Internal helper: HTTP GET a URL.

    Returns (final_url, status_code, html, error). On any failure the
    last element is a human-readable reason and html is None.

    When `allow_insecure=True`, certificate verification is skipped.
    Used as the SSL-retry fallback in `_http_get_with_fallback` for
    charities with hand-rolled hosting / self-signed certs.

    `user_agent` overrides the default identifying USER_AGENT. Most
    callers should leave this None; the override exists for sites
    that bot-filter the default identifier (Saxton Bampfylde does
    this — their public appointments page renders zero listings to
    `TrusteesUnlimitedMatcher/0.1` but renders normally to a
    browser-shaped UA).

    `extra_headers` merges into the request headers AFTER User-Agent
    is set. Use this for sites that need a fuller browser-like header
    set than UA alone — Accept, Accept-Language, Sec-Fetch-*, etc.
    Saxton Bampfylde's bot-filter checks these in addition to UA.
    """
    if not url or not url.strip():
        return None, None, None, "empty URL"

    # Charity Commission stores some URLs without a scheme, e.g. "www.foo.org".
    # Coerce to https:// so httpx will accept it.
    url = url.strip()
    if not url.startswith(("http://", "https://")):
        url = "https://" + url

    # Catch malformed URLs (paragraphs of text in the website field,
    # hostnames over the IDNA label limit) before they reach httpx and
    # crash with an opaque UnicodeEncodeError. Saves ~10s of wasted
    # connect-and-fail and gives the researcher a clearer reason.
    try:
        parsed = urlparse(url)
    except ValueError as e:
        return None, None, None, f"invalid URL: {e}"
    host_problem = _validate_hostname(parsed.hostname or "")
    if host_problem:
        return None, None, None, f"invalid URL: {host_problem}"

    headers = {"User-Agent": user_agent or USER_AGENT}
    if extra_headers:
        headers.update(extra_headers)

    try:
        with httpx.Client(
            timeout=TIMEOUT_SECONDS,
            follow_redirects=True,
            headers=headers,
            verify=not allow_insecure,
            proxy=proxy_for(url),
        ) as client:
            response = client.get(url)
    except httpx.TimeoutException:
        return None, None, None, "timeout"
    except httpx.ConnectError as e:
        return None, None, None, f"connection failed: {e}"
    except httpx.HTTPError as e:
        return None, None, None, f"http error: {e}"
    except Exception as e:  # noqa: BLE001 - we deliberately want a catch-all here
        return None, None, None, f"unexpected error: {type(e).__name__}: {e}"

    final_url = str(response.url)
    if response.status_code >= 400:
        return final_url, response.status_code, None, f"HTTP {response.status_code}"

    return final_url, response.status_code, response.text, None


def _http_get_with_fallback(
    url: str,
) -> tuple[Optional[str], Optional[int], Optional[str], Optional[str], bool]:
    """Like `_http_get` but with SSL-retry and HTTP fallback.

    Strategy (stops at first success):
    1. Try HTTPS with full SSL verification.
    2. If SSL/TLS-shaped error → retry with verify=False.
    3. If still failing AND the URL is HTTPS → try HTTP as a last resort.

    Returns (final_url, status_code, html, error, used_insecure_or_http).
    The extra boolean lets callers surface "we got this content but
    relaxed security to do so" as a transparency signal. Charities with
    broken SSL get scanned, but the researcher can see which ones.
    """
    final_url, status, html, error = _http_get(url)
    if html is not None:
        return final_url, status, html, error, False

    # SSL-shape retry — single extra attempt with verification disabled.
    if _is_ssl_error(error):
        final_url2, status2, html2, error2 = _http_get(url, allow_insecure=True)
        if html2 is not None:
            return final_url2, status2, html2, error2, True
        # Carry forward the most informative error (the second attempt's
        # error usually clarifies whether SSL was actually the cause).
        error = error2 or error

    # HTTP fallback — only if the original was HTTPS and we still have
    # nothing. Some charity sites are HTTP-only despite Charity Commission
    # records pointing at the bare domain.
    cleaned = url.strip()
    if cleaned and cleaned.startswith("https://"):
        http_url = "http://" + cleaned[len("https://"):]
        final_url3, status3, html3, error3 = _http_get(http_url)
        if html3 is not None:
            return final_url3, status3, html3, error3, True
        # If the HTTP attempt produced a clearer error, surface that.
        error = error3 or error

    return final_url, status, html, error, False


def fetch_page(url: str) -> FetchResult:
    """Fetch a single URL and return extracted readable text or an error.

    Uses the SSL-retry + HTTP-fallback chain in `_http_get_with_fallback`
    so charities with broken certs / HTTP-only hosting still get scanned.
    `used_relaxed_security=True` on the result if we had to relax to
    succeed.
    """
    final_url, status_code, html, error, used_relaxed = _http_get_with_fallback(url)

    # The url field reports the URL we attempted (post-scheme-coercion)
    # so callers can correlate results back to their input list.
    attempted_url = url.strip()
    if attempted_url and not attempted_url.startswith(("http://", "https://")):
        attempted_url = "https://" + attempted_url

    if error:
        return FetchResult(
            url=attempted_url, final_url=final_url,
            status_code=status_code, text=None, error=error,
            used_relaxed_security=used_relaxed,
        )

    text = extract_text(html)
    return FetchResult(
        url=attempted_url, final_url=final_url,
        status_code=status_code, text=text, error=None,
        used_relaxed_security=used_relaxed,
    )


def extract_text(html: str) -> str:
    """Strip HTML to visible text with nav/script/style noise removed.

    The goal is a body of text that's small and clean enough to feed to
    Claude without paying tokens for nav menus, scripts, footers, etc.
    """
    soup = BeautifulSoup(html, "html.parser")

    # Drop elements that contribute no useful information for vacancy detection.
    for tag in soup(["script", "style", "nav", "footer", "header", "noscript"]):
        tag.decompose()

    text = soup.get_text(separator=" ", strip=True)
    # Collapse runs of whitespace into single spaces.
    return " ".join(text.split())


def find_relevant_links(
    html: str,
    base_url: str,
    *,
    max_links: int = DEFAULT_MAX_SUBPAGES,
) -> list[str]:
    """Find subpage URLs likely to mention trustee recruitment.

    Returns up to `max_links` absolute URLs, ranked by how many
    RELEVANCE_KEYWORDS appear in each link's URL path and visible text.
    Filters out:

    - external links (only same-host links are followed)
    - the homepage itself
    - fragment-only links (#section)
    - mailto:/tel:/javascript: schemes
    - duplicate URLs (after stripping fragments)

    `base_url` is the homepage URL (post-redirect) used to resolve
    relative hrefs and to enforce same-host filtering.
    """
    soup = BeautifulSoup(html, "html.parser")
    base_host = urlparse(base_url).netloc.lower()
    base_path = urlparse(base_url).path or "/"

    # Score each unique URL by keyword count.
    scored: dict[str, int] = {}
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue

        absolute = urljoin(base_url, href)
        absolute, _ = urldefrag(absolute)  # drop #fragment

        parsed = urlparse(absolute)
        if parsed.scheme not in ("http", "https"):
            continue
        if parsed.netloc.lower() != base_host:
            continue
        if (parsed.path or "/") == base_path and not parsed.query:
            # Same as homepage, skip.
            continue

        link_text = a.get_text(separator=" ", strip=True).lower()
        path_lower = parsed.path.lower()
        haystack = f"{path_lower} {link_text}"

        score = sum(1 for kw in RELEVANCE_KEYWORDS if kw in haystack)
        if score == 0:
            continue

        # Keep the best score we've seen for this URL (a link can appear
        # multiple times on a page with different surrounding text).
        if absolute not in scored or score > scored[absolute]:
            scored[absolute] = score

    # Sort by score (desc), then URL (asc) for stable ordering.
    ranked = sorted(scored.items(), key=lambda kv: (-kv[1], kv[0]))
    return [url for url, _score in ranked[:max_links]]


@dataclass
class CharityScanResult:
    """Aggregate result of scanning one charity's website."""

    homepage_url: str
    homepage: FetchResult
    subpages: list[FetchResult] = field(default_factory=list)

    @property
    def combined_text(self) -> str:
        """All readable text from homepage + successfully-fetched subpages.

        Each page is prefixed with a header so Claude can tell which
        page each chunk of text came from when citing evidence.
        """
        chunks: list[str] = []

        if self.homepage.text:
            chunks.append(f"=== PAGE: {self.homepage.final_url or self.homepage.url} ===\n{self.homepage.text}")

        for sub in self.subpages:
            if sub.text:
                chunks.append(f"=== PAGE: {sub.final_url or sub.url} ===\n{sub.text}")

        return "\n\n".join(chunks)

    @property
    def has_any_content(self) -> bool:
        """True if at least one page (homepage or subpage) was fetched successfully."""
        if self.homepage.text:
            return True
        return any(sub.text for sub in self.subpages)


def scan_charity(
    homepage_url: str,
    *,
    max_subpages: int = DEFAULT_MAX_SUBPAGES,
) -> CharityScanResult:
    """Fetch a charity's homepage plus its most-relevant subpages.

    Returns the homepage result, a list of subpage fetch results, and
    a combined-text helper for handing to Claude. Errors at any stage
    are captured per-page and don't abort the scan. Uses the SSL-retry
    + HTTP-fallback chain so charities with broken cert hygiene still
    get scanned.
    """
    final_url, status_code, html, error, used_relaxed = _http_get_with_fallback(
        homepage_url
    )

    attempted_url = homepage_url.strip()
    if attempted_url and not attempted_url.startswith(("http://", "https://")):
        attempted_url = "https://" + attempted_url

    if error or not html:
        # Homepage failed — return early with no subpages to try.
        homepage_result = FetchResult(
            url=attempted_url, final_url=final_url,
            status_code=status_code, text=None,
            error=error or "no html returned",
            used_relaxed_security=used_relaxed,
        )
        return CharityScanResult(
            homepage_url=attempted_url, homepage=homepage_result, subpages=[],
        )

    homepage_result = FetchResult(
        url=attempted_url, final_url=final_url, status_code=status_code,
        text=extract_text(html), error=None,
        used_relaxed_security=used_relaxed,
    )

    # Discover relevant subpage URLs from the homepage's links.
    subpage_urls = find_relevant_links(html, final_url or attempted_url, max_links=max_subpages)

    # Fetch each subpage via fetch_page() which uses the same fallback
    # chain. Errors are kept in the FetchResult so the caller has
    # visibility into what failed without bringing the run down.
    subpages: list[FetchResult] = []
    for sub_url in subpage_urls:
        subpages.append(fetch_page(sub_url))

    return CharityScanResult(
        homepage_url=attempted_url, homepage=homepage_result, subpages=subpages,
    )


def main() -> None:
    if len(sys.argv) < 2:
        print("Usage: python src/website_scanner.py <url>")
        print()
        print("Examples:")
        print("  python src\\website_scanner.py www.abingdon-drama-club.com")
        print("  python src\\website_scanner.py https://www.theatre-centre.co.uk")
        sys.exit(1)

    url = sys.argv[1]
    print(f"Scanning charity: {url}")
    result = scan_charity(url)

    print()
    print("=== Homepage ===")
    print(f"  Tried:  {result.homepage.url}")
    print(f"  Final:  {result.homepage.final_url}")
    print(f"  Status: {result.homepage.status_code}")
    if result.homepage.error:
        print(f"  Error:  {result.homepage.error}")
        sys.exit(2)
    print(f"  Text:   {len(result.homepage.text):,} chars")

    print()
    print(f"=== Subpages discovered: {len(result.subpages)} ===")
    for sub in result.subpages:
        marker = "OK " if sub.text else "ERR"
        size = f"{len(sub.text):,} chars" if sub.text else f"({sub.error})"
        print(f"  [{marker}] {sub.final_url or sub.url}  -  {size}")

    combined = result.combined_text
    print()
    print(f"=== Combined text size: {len(combined):,} chars ===")
    print()
    print("=== First 2000 chars of combined text ===")
    print(combined[:2000])
    if len(combined) > 2000:
        print(f"\n... ({len(combined) - 2000:,} more chars)")


if __name__ == "__main__":
    main()
