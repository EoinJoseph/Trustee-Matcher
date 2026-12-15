// Display helpers shared by the match cards (3 Nov 2026 redesign).

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

// "2026-12-01" → "1 Dec", or "1 Dec 2027" outside the current year.
// Anything we can't parse confidently (e.g. "Rolling", "Closes 30 Nov
// 2026") is returned as written, minus a leading "Closes".
export function formatClosingDate(raw?: string | null): string | null {
  if (!raw) return null;
  const text = raw.trim().replace(/^closes?:?\s*/i, "");
  const iso = /^(\d{4})-(\d{2})-(\d{2})/.exec(text);
  if (iso) {
    const [y, m, d] = [Number(iso[1]), Number(iso[2]), Number(iso[3])];
    if (m >= 1 && m <= 12 && d >= 1 && d <= 31) {
      const sameYear = y === new Date().getFullYear();
      return `${d} ${MONTHS[m - 1]}${sameYear ? "" : ` ${y}`}`;
    }
  }
  return text || null;
}

// 1250000 → "£1.3m income", 85000 → "£85k income".
export function formatIncome(raw?: string | null): string | null {
  if (!raw) return null;
  const n = Number(raw);
  if (!isFinite(n) || n <= 0) return null;
  if (n >= 1_000_000) return `£${(n / 1_000_000).toFixed(n >= 10_000_000 ? 0 : 1)}m income`;
  if (n >= 1_000) return `£${Math.round(n / 1_000)}k income`;
  return `£${Math.round(n)} income`;
}

// "Closes 1 Dec", or just "Rolling" / "Ongoing" when there's no date.
export function closingPhrase(raw?: string | null): string | null {
  const text = formatClosingDate(raw);
  if (!text) return null;
  return /^(rolling|ongoing|open|no closing date)/i.test(text)
    ? text.charAt(0).toUpperCase() + text.slice(1)
    : `Closes ${text}`;
}

// "jane.doe@trustees-unlimited.co.uk" → "Jane". Used for the owner
// labels admins see on other researchers' work (4 Nov 2026).
export function ownerName(email?: string | null): string {
  if (!email) return "Shared";
  const first = email.split("@")[0].split(/[._-]/)[0] || email;
  return first.charAt(0).toUpperCase() + first.slice(1);
}
