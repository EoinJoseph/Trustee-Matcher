"""
Generate a stakeholder-friendly HTML report from the matched
advertised roles CSV.

Reads `outputs/robin_advertised_matches.csv` (produced by
`src/match_advertised.py`) and renders a clean, presentable HTML
page that TU's CEO or researchers can open in a browser, scan
the top matches in 30 seconds, click through to verify, or print
to PDF for a board meeting.

The page includes:

- Header: candidate name + generation timestamp + headline counts
- Summary panel: total matches, per-source breakdown, score
  distribution
- "Top matches" section: rich cards for the highest-scoring roles
  with all the verification info (charity, location, closing date,
  scoring rationale, link to the role on its source)
- Full ranked table: every match in score order, scannable
- Methodology footer: brief honest explanation of how the matches
  were filtered and ranked, plus the bespoke-curation framing —
  this is a researcher's shortlist tool, not a final
  recommendation

Output: `outputs/robin_advertised_matches.html` — a self-contained
HTML file with embedded CSS, no external dependencies, opens
straight in a browser, looks fine printed.

Run:
    python src\\generate_report.py
"""

import csv
import html

# Make `main` importable when run as a script from project root.
import os
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from main import ROBIN  # noqa: E402

INPUT_PATH = Path("outputs/robin_advertised_matches.csv")
OUTPUT_PATH = Path("outputs/robin_advertised_matches.html")

# How many matches to render as full cards in the "top matches"
# section. The rest fall into the table below.
TOP_MATCHES_COUNT = 15


def _read_matches() -> list[dict]:
    if not INPUT_PATH.exists():
        return []
    with open(INPUT_PATH, encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _e(s) -> str:
    """HTML-escape, treating None as empty."""
    if s is None or s == "":
        return ""
    return html.escape(str(s))


def _score_band_class(score: int) -> str:
    """CSS class name for a score, used for colour-banding cards."""
    if score >= 9:
        return "band-strong"
    if score >= 6:
        return "band-good"
    if score >= 3:
        return "band-fair"
    return "band-low"


def _score_band_label(score: int) -> str:
    if score >= 9:
        return "Strong fit"
    if score >= 6:
        return "Good fit"
    if score >= 3:
        return "Fair fit"
    return "Loose fit"


# -----------------------------------------------------------
# CSS (self-contained, system fonts, print-friendly)
# -----------------------------------------------------------

_CSS = """
:root {
  --text: #1a1a1a;
  --muted: #6b7280;
  --line: #e5e7eb;
  --bg: #fafafa;
  --card: #ffffff;
  --accent: #1e3a5f;
  --strong: #166534;
  --strong-bg: #f0fdf4;
  --good: #b45309;
  --good-bg: #fffbeb;
  --fair: #475569;
  --fair-bg: #f8fafc;
  --low: #94a3b8;
  --low-bg: #fafafa;
}
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; }
body {
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
  font-size: 15px;
  line-height: 1.5;
  color: var(--text);
  background: var(--bg);
}
.container {
  max-width: 980px;
  margin: 0 auto;
  padding: 32px 24px 64px;
}

/* Header */
header.report-head {
  border-bottom: 1px solid var(--line);
  padding-bottom: 20px;
  margin-bottom: 28px;
}
header.report-head h1 {
  font-size: 28px;
  font-weight: 700;
  margin: 0 0 4px 0;
  color: var(--accent);
  letter-spacing: -0.01em;
}
header.report-head .subtitle {
  color: var(--muted);
  font-size: 14px;
  margin: 0;
}
header.report-head .candidate-line {
  margin-top: 12px;
  font-size: 14px;
  color: var(--text);
}
header.report-head .candidate-line strong {
  color: var(--accent);
}

/* Summary panel */
.summary {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 12px;
  margin-bottom: 32px;
}
.summary .stat {
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 16px 18px;
}
.summary .stat .num {
  font-size: 24px;
  font-weight: 700;
  color: var(--accent);
  line-height: 1;
}
.summary .stat .label {
  font-size: 12px;
  color: var(--muted);
  margin-top: 6px;
  text-transform: uppercase;
  letter-spacing: 0.04em;
}

/* Section heading */
h2.section {
  font-size: 18px;
  font-weight: 700;
  margin: 32px 0 16px;
  color: var(--accent);
  padding-bottom: 6px;
  border-bottom: 1px solid var(--line);
}

/* Match cards */
.match-card {
  background: var(--card);
  border: 1px solid var(--line);
  border-left-width: 4px;
  border-radius: 6px;
  padding: 16px 20px;
  margin-bottom: 12px;
  page-break-inside: avoid;
}
.match-card.band-strong { border-left-color: var(--strong); background: var(--strong-bg); }
.match-card.band-good   { border-left-color: var(--good);   background: var(--good-bg); }
.match-card.band-fair   { border-left-color: var(--fair); }
.match-card.band-low    { border-left-color: var(--low);   background: var(--low-bg); }

.match-card .row1 {
  display: flex;
  align-items: baseline;
  gap: 12px;
  margin-bottom: 4px;
}
.match-card .score {
  font-size: 22px;
  font-weight: 700;
  color: var(--accent);
  min-width: 36px;
}
.match-card.band-strong .score { color: var(--strong); }
.match-card.band-good   .score { color: var(--good); }

.match-card .role-title {
  font-size: 17px;
  font-weight: 600;
  margin: 0;
  flex: 1;
}
.match-card .role-title a { color: var(--text); text-decoration: none; }
.match-card .role-title a:hover { text-decoration: underline; }

.match-card .source-tag {
  font-size: 11px;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  color: var(--muted);
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: 3px;
  padding: 2px 6px;
}

.match-card .charity {
  font-size: 14px;
  color: var(--muted);
  margin: 2px 0 8px 48px;
}
.match-card .meta {
  font-size: 13px;
  color: var(--muted);
  margin: 6px 0 8px 48px;
  display: flex;
  flex-wrap: wrap;
  gap: 14px;
}
.match-card .meta span { display: inline-flex; gap: 4px; align-items: baseline; }
.match-card .meta span::before {
  content: "";
  display: inline-block;
  width: 1px;
  background: var(--line);
  height: 12px;
  margin-right: 8px;
}
.match-card .meta span:first-child::before { display: none; }

.match-card .reasons {
  font-size: 13px;
  color: var(--text);
  margin: 8px 0 0 48px;
  font-style: italic;
}

.match-card .actions {
  margin: 10px 0 0 48px;
  font-size: 13px;
}
.match-card .actions a {
  color: var(--accent);
  text-decoration: none;
  margin-right: 14px;
}
.match-card .actions a:hover { text-decoration: underline; }

/* Score histogram */
.score-hist {
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: 6px;
  padding: 16px 20px;
  margin-bottom: 28px;
}
.score-hist h3 {
  font-size: 13px;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  color: var(--muted);
  margin: 0 0 12px 0;
  font-weight: 600;
}
.score-hist table {
  width: 100%;
  border-collapse: collapse;
}
.score-hist td {
  padding: 2px 6px;
  font-size: 13px;
  vertical-align: middle;
}
.score-hist td.score-num { width: 40px; text-align: right; font-weight: 600; color: var(--accent); }
.score-hist td.bar-cell { width: 100%; }
.score-hist .bar {
  height: 14px;
  background: var(--accent);
  opacity: 0.85;
  border-radius: 3px;
  display: inline-block;
}
.score-hist td.count { width: 60px; color: var(--muted); }

/* Full table */
table.full-list {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: 6px;
  overflow: hidden;
}
table.full-list th, table.full-list td {
  text-align: left;
  padding: 8px 12px;
  border-bottom: 1px solid var(--line);
}
table.full-list th {
  background: #f3f4f6;
  font-size: 11px;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  color: var(--muted);
  font-weight: 600;
}
table.full-list td.score { font-weight: 700; color: var(--accent); width: 40px; }
table.full-list tr:last-child td { border-bottom: none; }
table.full-list a { color: var(--accent); text-decoration: none; }
table.full-list a:hover { text-decoration: underline; }
table.full-list tr.band-strong { background: var(--strong-bg); }
table.full-list tr.band-good   { background: var(--good-bg); }

/* Footer */
footer {
  margin-top: 48px;
  padding-top: 16px;
  border-top: 1px solid var(--line);
  font-size: 12px;
  color: var(--muted);
}
footer p { margin: 6px 0; }
footer h3 { font-size: 12px; color: var(--muted); margin-bottom: 4px; text-transform: uppercase; letter-spacing: 0.05em; }

/* Print */
@media print {
  body { background: white; }
  .container { padding: 0; max-width: none; }
  .match-card { box-shadow: none; }
  a { color: var(--text); text-decoration: none; }
  .actions a::after { content: " (" attr(href) ")"; font-size: 10px; color: var(--muted); }
}
"""


# -----------------------------------------------------------
# Rendering
# -----------------------------------------------------------

def _render_top_card(row: dict) -> str:
    score = int(row.get("match_score") or 0)
    band = _score_band_class(score)
    band_label = _score_band_label(score)
    role_title = _e(row.get("role_title") or "(Untitled role)")
    role_url = _e(row.get("role_url") or "")
    charity = _e(row.get("charity_name") or "(Charity not specified)")
    source = _e((row.get("source") or "").upper())
    location = _e(row.get("location") or "")
    time_or_pay = _e(row.get("time_commitment") or row.get("salary") or "")
    closing = _e(row.get("closing_date") or "")
    reasons = _e(row.get("match_reasons") or "")

    meta_parts = []
    if location:
        meta_parts.append(f'<span>{location}</span>')
    if time_or_pay:
        meta_parts.append(f'<span>{time_or_pay}</span>')
    if closing:
        meta_parts.append(f'<span>Closes: {closing}</span>')
    meta_html = "".join(meta_parts)

    role_link = (
        f'<a href="{role_url}" target="_blank" rel="noopener noreferrer">{role_title}</a>'
        if role_url else role_title
    )
    actions = ""
    if role_url:
        actions = (
            f'<div class="actions">'
            f'<a href="{role_url}" target="_blank" rel="noopener noreferrer">View role on {source} →</a>'
            f'</div>'
        )

    reasons_html = f'<div class="reasons">Why: {reasons}</div>' if reasons else ""

    return (
        f'<div class="match-card {band}">'
        f'  <div class="row1">'
        f'    <div class="score">{score}</div>'
        f'    <h3 class="role-title">{role_link}</h3>'
        f'    <span class="source-tag">{source}</span>'
        f'  </div>'
        f'  <div class="charity">{charity} <span style="color:#9ca3af">·</span> <em style="color:#9ca3af">{band_label}</em></div>'
        f'  <div class="meta">{meta_html}</div>'
        f'  {reasons_html}'
        f'  {actions}'
        f'</div>'
    )


def _render_table_row(row: dict) -> str:
    score = int(row.get("match_score") or 0)
    band = _score_band_class(score)
    role_title = _e(row.get("role_title") or "")
    role_url = _e(row.get("role_url") or "")
    charity = _e(row.get("charity_name") or "")
    source = _e(row.get("source") or "")
    location = _e(row.get("location") or "")
    closing = _e(row.get("closing_date") or "")

    role_html = (
        f'<a href="{role_url}" target="_blank" rel="noopener noreferrer">{role_title}</a>'
        if role_url else role_title
    )

    return (
        f'<tr class="{band}">'
        f'  <td class="score">{score}</td>'
        f'  <td>{source}</td>'
        f'  <td>{role_html}</td>'
        f'  <td>{charity}</td>'
        f'  <td>{location}</td>'
        f'  <td>{closing}</td>'
        f'</tr>'
    )


def _render_score_histogram(matches: list[dict]) -> str:
    counts = Counter(int(r.get("match_score") or 0) for r in matches)
    if not counts:
        return ""
    max_count = max(counts.values())
    rows = []
    for score in sorted(counts.keys(), reverse=True):
        n = counts[score]
        width_pct = (n / max_count) * 100
        rows.append(
            f'<tr>'
            f'  <td class="score-num">{score}</td>'
            f'  <td class="bar-cell"><span class="bar" style="width:{width_pct:.1f}%"></span></td>'
            f'  <td class="count">{n}</td>'
            f'</tr>'
        )
    return (
        '<div class="score-hist">'
        '  <h3>Score distribution</h3>'
        '  <table>' + "".join(rows) + '</table>'
        '</div>'
    )


def render_report(matches: list[dict], candidate: dict) -> str:
    total = len(matches)
    source_counts = Counter((r.get("source") or "unknown") for r in matches)
    strong = sum(1 for r in matches if int(r.get("match_score") or 0) >= 9)
    good = sum(1 for r in matches if int(r.get("match_score") or 0) >= 6)

    candidate_name = _e(candidate.get("name", "Candidate"))
    primary_cause = _e(candidate.get("interests", {}).get("primary_cause", ""))
    home = _e(candidate.get("home_location", {}).get("town", ""))
    travel = ", ".join(_e(c) for c in candidate.get("geography", {}).get("willing_to_travel_to", []))

    generated = time.strftime("%-d %B %Y, %H:%M")

    # Top matches as cards
    top_cards = "\n".join(_render_top_card(r) for r in matches[:TOP_MATCHES_COUNT])

    # Full list as table
    table_rows = "\n".join(_render_table_row(r) for r in matches)

    # Source breakdown stats
    source_stats = ""
    for src, n in source_counts.most_common():
        source_stats += f'<div class="stat"><div class="num">{n}</div><div class="label">{_e(src)}</div></div>'

    histogram = _render_score_histogram(matches)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Trustee matches for {candidate_name} — Step on Board</title>
  <style>{_CSS}</style>
</head>
<body>
  <div class="container">
    <header class="report-head">
      <h1>Trustee matches</h1>
      <p class="subtitle">Step on Board / Trustees Unlimited · Generated {generated}</p>
      <p class="candidate-line">
        Matching for <strong>{candidate_name}</strong> ·
        Primary interest: {primary_cause} ·
        Home: {home} ·
        Will travel to: {travel}
      </p>
    </header>

    <section class="summary">
      <div class="stat">
        <div class="num">{total}</div>
        <div class="label">Total matches</div>
      </div>
      <div class="stat">
        <div class="num">{strong}</div>
        <div class="label">Strong fits (9+)</div>
      </div>
      <div class="stat">
        <div class="num">{good}</div>
        <div class="label">Good fits (6+)</div>
      </div>
      {source_stats}
    </section>

    {histogram}

    <h2 class="section">Top {min(TOP_MATCHES_COUNT, total)} matches</h2>
    {top_cards}

    <h2 class="section">Full ranked list ({total} roles)</h2>
    <table class="full-list">
      <thead>
        <tr>
          <th>Score</th>
          <th>Source</th>
          <th>Role</th>
          <th>Charity</th>
          <th>Location</th>
          <th>Closes</th>
        </tr>
      </thead>
      <tbody>
        {table_rows}
      </tbody>
    </table>

    <footer>
      <h3>How matches are ranked</h3>
      <p>
        Each role is screened against {candidate_name}'s profile on geography
        (must be reachable for an in-person trustee role) and closing date
        (must be more than 7 days away). Roles that pass the screen are
        scored on cause fit (performing arts +5, broader arts/culture +2),
        beneficiary focus (education / young people +3), skill match
        (finance, treasurer, governance, risk, tax, law — up to +3), and
        geographic proximity (+1). Higher scores reflect a closer fit to
        the candidate's brief; the researcher's curation is the final word.
      </p>
      <p>
        Sources currently in scope: Reach Volunteering, NCVO Jobs (a
        CharityJob feed), and Third Sector Jobs. Roles posted only on
        members-only platforms (e.g. Nurole) or on private mandates from
        executive search firms are out of automated scope and require
        researcher discretion. The unadvertised half of the matcher (small
        UK charities under £1M income with evidence of an open trustee
        position on their own website) is in development and will run
        alongside this advertised side once enabled.
      </p>
      <h3 style="margin-top: 16px">Verification</h3>
      <p>
        Every role above has a clickable link to its source — Step on Board
        researchers should click through to verify the role is still open
        and that the role description matches the candidate's brief before
        presenting any of these to a candidate.
      </p>
    </footer>
  </div>
</body>
</html>
"""


def main() -> None:
    matches = _read_matches()
    if not matches:
        print(f"No matches CSV found at {INPUT_PATH}")
        print("Run `python src/match_advertised.py` first.")
        sys.exit(1)

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    html_content = render_report(matches, ROBIN)
    OUTPUT_PATH.write_text(html_content, encoding="utf-8")

    size_kb = len(html_content) / 1024
    print(f"Generated {OUTPUT_PATH}")
    print(f"  {len(matches):,} matches rendered")
    print(f"  {size_kb:.1f} KB")
    print()
    print("Open it locally in your browser:")
    print(f"  start {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
