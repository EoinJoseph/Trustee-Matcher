"""
Date parsing + classification utilities used by both match pipelines.

Closing dates show up in two places in this codebase:

- Advertised roles: scraped from job-board listings as free-text strings
  (e.g. "Friday, May 15, 2026" / "4 May 2026" / "2026-05-15").
- Unadvertised roles: extracted from charity-website text by Claude and
  written to the matches CSV (e.g. "13/03/2026" / "Sunday 10 May" / "").

Both pipelines need the same robust parser and the same expired-or-not
classifier — which previously lived as a private helper inside
`match_advertised.py`. Lifting it here means we have one canonical
implementation of "is this role still open?" rather than two that drift.

Public API:

- `parse_closing_date(s)` — best-effort parse of a closing-date string,
  returns `datetime` or `None`.
- `classify_closing_status(s)` — returns a short status string suitable
  for a CSV column: "open" / "expired" / "no date" / "unparseable".
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Optional


def parse_closing_date(s: Optional[str]) -> Optional[datetime]:
    """Best-effort parse of a closing-date string into a datetime.

    Handles the formats we've seen in the wild:

        4 May 2026                 (most job boards)
        Friday, May 15, 2026       (NCVO)
        13/03/2026                 (UK numeric)
        2026-05-15                 (ISO)
        Sunday 10 May              (year omitted — assume current year,
                                    rolling forward to next if past)

    Returns None when nothing matches; callers decide what to do with that
    (typically: keep the row, mark as "unparseable" so the researcher
    can eyeball it).
    """
    if not s or not s.strip():
        return None

    # Strip ordinal suffixes ("13th" → "13") so "%d %B" formats parse.
    cleaned = re.sub(r"(\d+)(st|nd|rd|th)\b", r"\1", s.strip(), flags=re.IGNORECASE)
    cleaned = " ".join(cleaned.split())

    # Strip time-of-day noise. Charity sites and the deadlines Claude
    # extracts often include a wall-clock time ("midday, Friday 13
    # February 2026" / "13 February 2026 at 5pm" / "by 11:59pm,
    # Sunday 10 May") that strptime can't handle in the same call as
    # the date itself. Pulling it out leaves us a clean date string
    # that the formats below can parse, and we don't lose information
    # the researcher cares about (the date is what matters for the
    # open / expired classification).
    _TIME = r"(?:midday|noon|midnight|\d{1,2}(?::\d{2})?\s*(?:am|pm))"
    cleaned = re.sub(
        rf"^(?:by\s+|at\s+|before\s+|until\s+)?{_TIME}\s*(?:on\s+)?[,\s]*",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        rf"[,\s]+(?:at\s+|by\s+)?{_TIME}\s*$",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = cleaned.strip()

    # NCVO formats dates as "Friday, May 15, 2026" — strip the leading day name.
    m = re.match(
        r"^(?:Mon|Tues?|Wed(?:nes)?|Thur?s?|Fri|Sat|Sun)[a-z]*,?\s*(.*)$",
        cleaned,
        flags=re.IGNORECASE,
    )
    if m:
        cleaned = m.group(1).strip()

    formats_with_year = [
        "%d %B %Y",       # 4 May 2026
        "%d %b %Y",       # 4 May 2026 (abbreviated)
        "%B %d, %Y",      # May 4, 2026
        "%b %d, %Y",      # May 4, 2026 (abbreviated)
        "%Y-%m-%d",       # ISO
        "%d/%m/%Y",       # 04/05/2026 (UK)
    ]
    for fmt in formats_with_year:
        try:
            return datetime.strptime(cleaned, fmt)
        except ValueError:
            continue

    # No year given — assume current year, roll forward if already past.
    formats_no_year = ["%d %B", "%d %b", "%B %d", "%b %d"]
    today = datetime.now()
    for fmt in formats_no_year:
        try:
            d = datetime.strptime(cleaned, fmt)
            d = d.replace(year=today.year)
            if d < today:
                d = d.replace(year=today.year + 1)
            return d
        except ValueError:
            continue

    return None


def classify_closing_status(
    s: Optional[str],
    *,
    now: Optional[datetime] = None,
) -> str:
    """Classify a closing-date string into one of four buckets.

    Returns one of:

    - `"no date"`     — nothing supplied (charity didn't list one)
    - `"unparseable"` — text was supplied but our parser couldn't read it
    - `"expired"`     — date parsed and is in the past
    - `"open"`        — date parsed and is today or in the future

    Note: we deliberately do NOT silently drop expired rows — researcher
    trust depends on visibility. The CSV gets a column the researcher
    can sort or filter on themselves. See `docs/considerations.md`
    "Researcher-facing output" for the design rationale.

    `now` is injectable for deterministic tests; defaults to wall clock.
    """
    if not s or not s.strip():
        return "no date"

    parsed = parse_closing_date(s)
    if parsed is None:
        return "unparseable"

    today = now or datetime.now()
    # Compare on date only — a role closing "today" is still open until
    # midnight, even if we look at it at 11:55am.
    if parsed.date() < today.date():
        return "expired"
    return "open"
