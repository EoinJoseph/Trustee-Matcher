"""
Shared utilities used by every source scraper.

Centralised here to keep the four scrapers (Reach, NCVO, Third Sector,
ArtsJobs — and any future ones) reading and behaving consistently.
Without this, the same helper drifts in subtle ways across files,
which is the failure mode that makes "vibe-coded" codebases unreadable
after a few months. One canonical implementation, four importers.

If you find yourself about to copy-paste a small helper into a new
scraper, add it here instead.

What lives here:

- `is_voluntary_role(salary)` — heuristic to drop paid full-time staff
  hires that leak through trustee/board search filters
- `_PAID_ROLE_RE` — the regex underpinning the above; exposed so a
  scraper can do its own £-amount detection if needed
- `clean_text(text)` — collapse whitespace, strip trailing
  ellipses/punctuation, return None on empty
- `abs_url(href, base)` — turn a relative href into an absolute URL
  using the given base; returns None on empty/unsupported schemes
"""

import re
from typing import Optional

# -----------------------------------------------------------
# Voluntary / paid classifier
# -----------------------------------------------------------

# Salary-string patterns that indicate a paid job (full-time / staff
# role) rather than a voluntary trustee position. Matches "£25,000",
# "£25k", "25,000 per annum", "Up to £40,000", "Salary: ...", and
# similar.
_PAID_ROLE_RE = re.compile(
    r"(£\s*\d|"                                          # leading £ + digit
    r"\d{2,3}\s*[,.]?\s*\d{3}\s*(per|/|p\.?a\.?|year)|"  # 25,000 per annum
    r"\d+\s*k\s+per|"                                     # 25k per
    r"salary)",
    re.IGNORECASE,
)


def is_voluntary_role(salary: Optional[str]) -> bool:
    """True if the salary string indicates a voluntary trustee /
    governance role rather than a paid staff hire.

    Heuristic:
    - "unpaid" / "voluntary" / "volunteer" / "expenses" anywhere
      in the salary line → voluntary (kept).
    - "£" followed by digits, or "per annum" / "p.a." / "salary"
      → paid (rejected).
    - Empty / missing / ambiguous → kept (let downstream decide).

    The default-to-keep behaviour means borderline cases survive the
    scrape; the matcher's other filters (geography, closing date,
    candidate avoid-list) will cull anything genuinely off-target.
    """
    s = (salary or "").lower()

    if "unpaid" in s or "voluntary" in s or "volunteer" in s or "expenses" in s:
        return True

    if _PAID_ROLE_RE.search(s):
        return False

    return True


# -----------------------------------------------------------
# Text + URL hygiene
# -----------------------------------------------------------

def clean_text(text: Optional[str]) -> Optional[str]:
    """Collapse whitespace and strip trailing ellipsis/dot/comma.

    Returns None on empty input or all-whitespace input. Most scrapers
    care more about None-vs-empty than they do about preserving the
    exact whitespace of the source HTML.
    """
    if not text:
        return None
    text = " ".join(text.split())
    text = text.rstrip("….,;: ").strip()
    return text or None


def abs_url(href: Optional[str], base: str) -> Optional[str]:
    """Turn a relative href into an absolute URL using the given base.

    - If href is already absolute (http:// or https://), return as-is.
    - If href starts with /, prepend the base (with trailing slash
      stripped to avoid // in the result).
    - Anything else (including mailto:, javascript:, fragment-only,
      protocol-relative) → None. Scrapers should never want to
      follow those.
    """
    if not href:
        return None
    if href.startswith(("http://", "https://")):
        return href
    if href.startswith("/"):
        return base.rstrip("/") + href
    return None
