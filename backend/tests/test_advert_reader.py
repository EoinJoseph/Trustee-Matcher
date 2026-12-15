"""advert_reader: the matcher reads the full advert and role pack (11 Nov 2026)."""

from __future__ import annotations

import advert_reader as ar

BOARD = "https://www.charityjob.co.uk/volunteer-jobs/coach-core-foundation/trustee/1087133"
PACK = "https://www.coachcore.org/careers/trustee-role-pack.pdf"

PAGES = {
    BOARD: {
        "text": "Trustee (HR and people focus). Coach Core Foundation trains young people as sports coaches. "
                "We are looking for a trustee with senior HR and people leadership experience. "
                "Hybrid board meetings in central London. " + "More detail. " * 60,
        "links": [("Download the role pack", PACK), ("Share on Facebook", "https://facebook.com/x"), ("Home", "/")],
        "final_url": BOARD,
    },
    PACK: {
        "text": "Person specification: HR director or CPO level experience, employment law, wellbeing. "
                "Closing date: 6 December 2030 at 18:00. " + "Pack detail. " * 40,
        "links": [],
        "final_url": PACK,
    },
}


def fake_fetch(calls):
    def f(url):
        calls.append(url)
        return PAGES.get(url)
    return f


def test_reads_advert_and_role_pack(tmp_path):
    calls: list[str] = []
    rows = [{"role_title": "Trustee", "role_url": BOARD, "description": None, "closing_date": ""}]
    stats = ar.enrich(rows, fetch=fake_fetch(calls), cache_path=tmp_path / "c.sqlite")
    d = rows[0]["description"]
    assert "[Full advert]" in d and "senior HR and people leadership" in d
    assert "[Role pack / charity page: " + PACK in d and "employment law" in d
    assert rows[0]["closing_date"].startswith("6 December 2030")
    assert stats == {"needed": 1, "from_cache": 0, "fetched": 1, "failed": 0, "closing_found": 1}
    assert "https://facebook.com/x" not in calls


def test_cache_means_one_fetch_per_advert(tmp_path):
    calls: list[str] = []
    cache = tmp_path / "c.sqlite"
    ar.enrich([{"role_url": BOARD, "description": ""}], fetch=fake_fetch(calls), cache_path=cache)
    calls.clear()
    rows = [{"role_url": BOARD, "description": ""}]
    stats = ar.enrich(rows, fetch=fake_fetch(calls), cache_path=cache)
    assert calls == [] and stats["from_cache"] == 1 and "senior HR" in rows[0]["description"]


def test_long_descriptions_and_failures_left_alone(tmp_path):
    long_desc = "x" * 2000
    rows = [
        {"role_url": BOARD, "description": long_desc},
        {"role_url": "https://dead.example/role", "description": "short teaser"},
        {"role_url": "", "description": ""},
    ]
    stats = ar.enrich(rows, fetch=lambda u: None, cache_path=tmp_path / "c.sqlite")
    assert rows[0]["description"] == long_desc
    assert rows[1]["description"] == "short teaser"
    assert stats["needed"] == 1 and stats["failed"] == 1


def test_existing_closing_date_not_overwritten(tmp_path):
    rows = [{"role_url": BOARD, "description": "", "closing_date": "1 Jan 2031"}]
    ar.enrich(rows, fetch=fake_fetch([]), cache_path=tmp_path / "c.sqlite")
    assert rows[0]["closing_date"] == "1 Jan 2031"


def test_html_extraction_prefers_main_content():
    html = """<html><body><nav>Jobs Login Sign up</nav>
    <main><h1>Trustee</h1><p>We need a trustee with HR experience. """ + "Detail. " * 80 + """</p>
    <a href="/files/role-description.pdf">Role description</a></main>
    <footer>Cookie policy</footer></body></html>"""
    text, links = ar._main_text_from_html(html)
    assert "HR experience" in text and "Cookie policy" not in text and "Login" not in text
    assert ("Role description", "/files/role-description.pdf") in links
