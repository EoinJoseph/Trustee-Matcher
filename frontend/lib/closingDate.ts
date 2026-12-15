// Closing-date parsing for advertised trustee roles.
//
// The advertised CSV's `closing_date` column is free-text from
// whatever scraper produced it — Reach gives "25 May 2026", NCVO
// "Sunday, May 31, 2026", Third Sector "Sun, 31 May 2026", and
// occasionally prefixed strings like "Midday on 26 May 2026" or
// "9 a.m. Monday 22nd June" (year sometimes omitted). A subset
// is genuinely unparseable ("CLOSED FOR APPLICATIONS").
//
// Jane Doe's task #168: hide roles closing within 7 days from today
// on the matches view (default hidden, with a toggle). The backend
// already excludes roles whose scrape-time `days_left <= 7`, but
// by the time a researcher views matches the gap may have shrunk
// to under 7 days — so we recompute against TODAY in the browser.
//
// Strategy: strip common prefixes, run `Date.parse`, and floor the
// resulting (date - now) into whole days. If parsing fails OR the
// row has no closing_date at all, return null — caller treats that
// as "don't filter, don't pill".

// Strip leading clutter like "Midday on", "9 a.m. Monday", "By "
// before parsing. Conservative — only consume well-known prefixes
// so we don't accidentally hide the actual date.
function stripPrefix(raw: string): string {
  let s = raw.trim();
  // "Midday on 26 May 2026" -> "26 May 2026"
  s = s.replace(/^(midday|midnight|noon)\s+on\s+/i, "");
  s = s.replace(/^by\s+/i, "");
  // "9 a.m. Monday 22nd June" -> "Monday 22nd June" (then "22nd June")
  s = s.replace(/^\d{1,2}(:\d{2})?\s*(a\.?m\.?|p\.?m\.?)\s*/i, "");
  // "22nd June" -> "22 June" (Date.parse handles "22 June" but not "22nd")
  s = s.replace(/(\d+)(st|nd|rd|th)\b/gi, "$1");
  return s;
}

// Returns whole-day count from today (calendar-day boundary) to the
// closing date. Examples (with today = 2026-05-27 00:00 local):
//   "27 May 2026"   -> 0   (closes today)
//   "28 May 2026"   -> 1
//   "3 Jun 2026"    -> 7
//   "26 May 2026"   -> -1  (yesterday — already expired)
// Returns null when the input is empty / unparseable / clearly a
// non-date sentinel like "CLOSED FOR APPLICATIONS".
export function daysUntilClosing(
  closingDateRaw: string | undefined | null,
): number | null {
  if (!closingDateRaw) return null;
  const trimmed = closingDateRaw.trim();
  if (!trimmed) return null;
  // Bail on obvious non-date sentinels — `Date.parse` would otherwise
  // try its luck and occasionally return something nonsensical.
  if (/^(closed|tbc|tba|rolling|n\/a|none)\b/i.test(trimmed)) {
    return null;
  }

  const cleaned = stripPrefix(trimmed);
  const ms = Date.parse(cleaned);
  if (Number.isNaN(ms)) {
    // One more attempt: if the string lacks a year ("31 May"), pin
    // it to the current year. This intentionally over-matches (May
    // 2027 listings parsed in May 2026 would land in 2026), but the
    // alternative is leaving them un-flagged. The filter only HIDES
    // when 0 <= diff < 7, so a year mis-attribution that produces a
    // very-negative diff falls through safely.
    const withYear = `${cleaned} ${new Date().getFullYear()}`;
    const ms2 = Date.parse(withYear);
    if (Number.isNaN(ms2)) return null;
    return dayDiff(ms2);
  }
  return dayDiff(ms);
}

// Floor (closing - today) into whole days at the local calendar
// boundary. Today is computed at midnight local time so a date of
// "27 May 2026" returns 0 throughout the day, not "the past" after
// noon. msPerDay is a constant — DST shifts can briefly skew this by
// an hour twice a year, immaterial at day-granularity.
function dayDiff(closingMs: number): number {
  const now = new Date();
  const todayMidnight = new Date(
    now.getFullYear(),
    now.getMonth(),
    now.getDate(),
  ).getTime();
  const closingMidnight = new Date(closingMs);
  closingMidnight.setHours(0, 0, 0, 0);
  return Math.round((closingMidnight.getTime() - todayMidnight) / 86_400_000);
}

// "Closing soon" = parseable, in the future, less than 7 calendar
// days away. Roles already past closing fall through (the existing
// flow surfaces them unchanged — they're a separate "expired" case
// the researcher reviews differently).
export function isClosingSoon(
  closingDateRaw: string | undefined | null,
): boolean {
  const d = daysUntilClosing(closingDateRaw);
  if (d === null) return false;
  return d >= 0 && d < 7;
}
