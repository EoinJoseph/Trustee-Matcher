"""Tests for the 3 Nov 2026 source-health work and scraper fixes."""

from __future__ import annotations

import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

MATCHER_DIR = Path(__file__).resolve().parent.parent / "app" / "matcher"
if str(MATCHER_DIR) not in sys.path:
    sys.path.insert(0, str(MATCHER_DIR))


# ---------- source_health ----------

def test_is_stale_respects_age_limit(tmp_path, monkeypatch):
    import source_health

    monkeypatch.delenv("MAX_SOURCE_AGE_DAYS", raising=False)
    f = tmp_path / "x_trustee_roles.csv"
    f.write_text("role_title\n")
    assert source_health.is_stale(f) is False
    old = time.time() - 20 * 86400
    os.utime(f, (old, old))
    assert source_health.is_stale(f) is True
    monkeypatch.setenv("MAX_SOURCE_AGE_DAYS", "30")
    assert source_health.is_stale(f) is False
    monkeypatch.setenv("MAX_SOURCE_AGE_DAYS", "0")
    assert source_health.is_stale(f) is False


def test_record_attempt_tracks_failures(tmp_path, monkeypatch):
    import source_health

    monkeypatch.setattr(source_health, "HEALTH_PATH", tmp_path / "h.json")
    source_health.record_attempt("a.py", False, "fetching...\n    ERROR: HTTP 403\n", 2)
    source_health.record_attempt("a.py", False, "ERROR: HTTP 403", 2)
    entry = source_health.read_all()["a.py"]
    assert entry["consecutive_failures"] == 2
    assert entry["last_error"] == "ERROR: HTTP 403"
    assert "last_success_at" not in entry
    source_health.record_attempt("a.py", True, "ok", 0)
    entry = source_health.read_all()["a.py"]
    assert entry["consecutive_failures"] == 0
    assert entry["last_error"] is None
    assert entry["last_success_at"]


def test_matcher_skips_stale_source_csvs(tmp_path, monkeypatch):
    import match_advertised

    monkeypatch.delenv("MAX_SOURCE_AGE_DAYS", raising=False)
    fresh = tmp_path / "fresh_trustee_roles.csv"
    stale = tmp_path / "stale_trustee_roles.csv"
    for f in (fresh, stale):
        f.write_text("role_title\nTrustee\n")
    old = time.time() - 60 * 86400
    os.utime(stale, (old, old))
    monkeypatch.setattr(match_advertised, "INPUT_DIR", tmp_path)
    assert [p.name for p in match_advertised._discover_sources()] == [fresh.name]


# ---------- scraper fixes ----------

SAXBAM_NOV_2026 = """
<div class="rolelist"><div class="rolelist-card">
  <div class="rolelist-section2"><h2 class="rolelist-role">Trustees, WRAP (XBDXF)</h2>
  <p class="rolelist-company">WRAP</p></div>
  <div class="rolelist-section3"><p class="rolelist-closingdatetime">Closing Date: 04/11/2026 12:00</p>
  <p class="rolelist-sector">Board,Social Impact</p></div>
  <a href="/advert-details/?id=f7e9" class="rolelist-link">View advert</a>
</div></div>
"""


def test_saxbam_parses_new_rolelist_markup():
    from saxbam_scraper import parse_html

    roles = parse_html(SAXBAM_NOV_2026)
    assert len(roles) == 1
    r = roles[0]
    assert r.role_title == "Trustees, WRAP (XBDXF)"
    assert r.charity_name == "WRAP"
    assert r.closing_date == "04/11/2026 12:00"
    assert r.role_url == "https://roles.saxbam.com/advert-details/?id=f7e9"


def test_saxbam_still_parses_old_adlist_markup():
    from saxbam_scraper import parse_html

    html = SAXBAM_NOV_2026.replace("rolelist", "adlist")
    assert len(parse_html(html)) == 1


CAMPBELL_AJAX_CARD = """
<div class="vc_grid-item-mini vc_clearfix"><div class="vc_gitem-zone vc_gitem-zone-c"><div class="vc_gitem-zone-mini">
<div class="vc_custom_heading vc_gitem-post-data"><p><a href="https://www.campbelltickell.com/ct-current-vacancies/st-basils/" class="vc_gitem-link">Director/Trustee (ICT &amp; Cyber Security)</a></p></div>
<div class="vc_gitem-acf company field_65154265cb2f0">St Basils</div>
<div class="vc_gitem-acf type field_6542408f5e885">Non-Executive</div>
<div class="vc_gitem-acf location field_6515438e4a692">West Midlands/remote</div>
</div></div></div>
"""


def test_campbell_tickell_parses_ajax_grid_card():
    from campbell_tickell_scraper import _is_board_role, parse_html

    roles = parse_html(CAMPBELL_AJAX_CARD)
    assert len(roles) == 1
    assert roles[0].charity_name == "St Basils"
    assert _is_board_role(roles[0])


def test_campbell_tickell_ajax_needs_grid_settings():
    from campbell_tickell_scraper import _grid_ajax_html

    assert _grid_ajax_html("<html><body>no grid</body></html>") is None


def test_green_park_parses_portal_records():
    from green_park_scraper import _is_trustee_shaped, parse_portal_records

    payload = {
        "MoreRecords": False,
        "Records": [
            {
                "Id": "77958c96",
                "Attributes": [
                    {"Name": "colleagu_workingataddresscity", "Value": "London", "FormattedValue": ""},
                    {"Name": "a_3a.colleagu_industrylookup", "Value": {"Name": "Arts & Culture Funders"}, "FormattedValue": "Arts & Culture Funders"},
                    {"Name": "colleagu_hiringcompany", "Value": {"Name": "Royal Commonwealth Society"}, "FormattedValue": "Royal Commonwealth Society"},
                    {"Name": "colleagu_name", "Value": "Trustees", "FormattedValue": ""},
                    {"Name": "statuscode", "Value": {"Value": 752020000}, "FormattedValue": "Live"},
                ],
            },
            {
                "Id": "closed1",
                "Attributes": [
                    {"Name": "colleagu_name", "Value": "Chair", "FormattedValue": ""},
                    {"Name": "statuscode", "Value": {"Value": 2}, "FormattedValue": "Closed"},
                ],
            },
        ],
    }
    roles = parse_portal_records(payload)
    assert len(roles) == 1
    r = roles[0]
    assert r.role_title == "Trustees"
    assert r.charity_name == "Royal Commonwealth Society"
    assert r.location == "London"
    assert r.role_url == "https://greenpark.powerappsportals.com/Job-Details/?id=77958c96"
    assert _is_trustee_shaped(r.role_title)


def test_women_on_boards_retired():
    from refresh_advertised_sources import _SCRAPERS
    from source_status import SOURCE_STATUS

    assert "women_on_boards_scraper.py" not in {s for _, s in _SCRAPERS}
    assert SOURCE_STATUS["women_on_boards_scraper.py"]["status"] == "deprecated"


# ---------- daily refresh ----------

def test_daily_refresh_next_run_handles_bst():
    from app.daily_refresh import next_run_after

    # 06:00 UTC on 3 Nov (GMT) -> next 05:00 London is 4 Nov 05:00 GMT.
    nxt = next_run_after(datetime(2026, 11, 3, 6, 0, tzinfo=timezone.utc), 5)
    assert (nxt.month, nxt.day, nxt.hour) == (11, 4, 5)
    # 03:00 UTC on 1 Jul (BST, = 04:00 local) -> same day 05:00 BST (04:00 UTC).
    nxt = next_run_after(datetime(2026, 7, 1, 3, 0, tzinfo=timezone.utc), 5)
    assert (nxt.day, nxt.hour) == (1, 5)
    assert nxt.astimezone(timezone.utc).hour == 4


# ---------- OSCR / CCNI register refresh ----------

def _oscr_zip(name: str = "CharityExport-03-Nov-2026.csv", size: int = 1_200_000) -> bytes:
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(name, "Charity Number,Charity Name\n" + "SC000001,X\n" * (size // 11))
    return buf.getvalue()


def test_extract_oscr_csv_keeps_export_name():
    import register_refresh

    name, data = register_refresh.extract_oscr_csv(_oscr_zip())
    assert name == "CharityExport-03-Nov-2026.csv"
    assert data.startswith(b"Charity Number")


def test_refresh_oscr_writes_one_current_file(tmp_path, monkeypatch):
    import register_refresh

    monkeypatch.setattr(register_refresh, "OSCR_DIR", tmp_path)
    (tmp_path / "CharityExport-02-May-2026.csv").write_text("old")
    old = time.time() - 30 * 86400
    os.utime(tmp_path / "CharityExport-02-May-2026.csv", (old, old))
    monkeypatch.setattr(register_refresh, "_get", lambda url: _oscr_zip())
    msg = register_refresh.refresh_oscr()
    assert "downloaded" in msg
    assert [p.name for p in tmp_path.iterdir()] == ["CharityExport-03-Nov-2026.csv"]
    # Fresh now, so a second call is a no-op.
    assert "fresh" in register_refresh.refresh_oscr()


def test_refresh_ccni_rejects_html(tmp_path, monkeypatch):
    import register_refresh

    monkeypatch.setattr(register_refresh, "CCNI_DIR", tmp_path)
    monkeypatch.setattr(register_refresh, "_get", lambda url: b"<!DOCTYPE html><html>")
    results = register_refresh.ensure_fresh()
    assert any("CCNI refresh failed" in r for r in results)
    assert list(tmp_path.glob("charitydetails_*.csv")) == []


def test_refresh_ccni_writes_loader_compatible_name(tmp_path, monkeypatch):
    import register_refresh
    from ccni_loader import find_latest_ccni_csv

    monkeypatch.setattr(register_refresh, "CCNI_DIR", tmp_path)
    monkeypatch.setattr(
        register_refresh,
        "_get",
        lambda url: b"Reg charity number,Charity name,Status\n100001,Test NI Charity,Registered\n",
    )
    register_refresh.refresh_ccni(force=True)
    assert find_latest_ccni_csv(tmp_path) is not None


# ---------- NHS England RSS fallback ----------

NHS_FEED = """<?xml version="1.0"?><rss><channel>
<item>
  <title>Avon and Wiltshire Mental Health Partnership NHS Trust, Chair</title>
  <link>https://www.england.nhs.uk/non-executive-opportunities/2026/11/03/avon-chair/</link>
  <pubDate>Tue, 03 Nov 2026 10:40:33 +0000</pubDate>
  <description><![CDATA[Shape the future of mental health services across the South West [&#8230;]]]></description>
</item>
<item>
  <title>NHS Supporting Tomorrow&#8217;s Leaders scheme</title>
  <link>https://www.england.nhs.uk/non-executive-opportunities/2026/10/01/scheme/</link>
  <pubDate>Thu, 01 Oct 2026 09:00:00 +0000</pubDate>
</item>
</channel></rss>"""


def test_nhs_feed_parses_items():
    from nhs_ned_scraper import _is_trustee_shaped, _looks_like_scheme, parse_feed

    roles = parse_feed(NHS_FEED)
    assert len(roles) == 2
    r = roles[0]
    assert r.charity_name == "Avon and Wiltshire Mental Health Partnership NHS Trust"
    assert r.role_title == "Chair"
    assert r.posted_date == "2026-11-03"
    assert r.role_url.endswith("/avon-chair/")
    assert r.description.startswith("Shape the future")
    kept = [x for x in roles if _is_trustee_shaped(x.role_title) and not _looks_like_scheme(x.role_title)]
    assert len(kept) == 1


# ---------- CCEW monthly refresh ----------

def test_ccew_stale_without_stamp_and_fresh_after(tmp_path, monkeypatch):
    import register_bootstrap as rb

    stamp = tmp_path / "ccew_last_ingest.json"
    monkeypatch.setattr(rb, "_ccew_stamp_path", lambda: stamp)
    assert rb.ccew_is_stale() is True
    stamp.write_text('{"at": "2026-11-03T05:00:00+00:00"}')
    assert rb.ccew_is_stale(datetime(2026, 11, 20, tzinfo=timezone.utc)) is False
    assert rb.ccew_is_stale(datetime(2026, 12, 4, tzinfo=timezone.utc)) is True


def test_ccew_refresh_downloads_three_files_and_stamps(tmp_path, monkeypatch):
    import download_register as dr
    import register_bootstrap as rb

    stamp = tmp_path / "out" / "ccew_last_ingest.json"
    monkeypatch.setattr(rb, "_ccew_stamp_path", lambda: stamp)
    monkeypatch.setattr(rb, "_data_dir", lambda: tmp_path / "raw")
    got = []
    monkeypatch.setattr(dr, "download_file", lambda name, desc: got.append(name))
    monkeypatch.setattr(dr, "extract_zip", lambda name: None)
    monkeypatch.setattr(rb, "_ingest_ccew", lambda: None)
    assert rb.refresh_ccew_if_stale() == "CCEW refreshed"
    assert got == list(rb._CCEW_FILES)
    assert stamp.exists()
    assert rb.refresh_ccew_if_stale().startswith("CCEW fresh")


def test_ccew_refresh_failure_keeps_going(tmp_path, monkeypatch):
    import download_register as dr
    import register_bootstrap as rb

    monkeypatch.setattr(rb, "_ccew_stamp_path", lambda: tmp_path / "s.json")
    monkeypatch.setattr(rb, "_data_dir", lambda: tmp_path / "raw")

    def boom(name, desc):
        raise OSError("network down")

    monkeypatch.setattr(dr, "download_file", boom)
    assert rb.refresh_ccew_if_stale().startswith("CCEW refresh failed")
    assert not (tmp_path / "s.json").exists()
    assert rb._bootstrap_lock.acquire(blocking=False)
    rb._bootstrap_lock.release()


# ---------- Geography rule + rubric version (3 Nov 2026) ----------

def test_geography_rule_in_every_scoring_prompt():
    import advertised_evaluator as ae
    import claude_evaluator as ce
    from app.matcher.prompt_rules import GEOGRAPHY_RULE

    brief = {"name": "X", "facts": [{"label": "Locations they want roles", "value": "London"}]}
    assert GEOGRAPHY_RULE in ae.build_prompt(brief, {"role_title": "Trustee", "location": "Leeds"})
    assert GEOGRAPHY_RULE in ce.build_prompt(brief, "Some Charity", "We need trustees.")


def test_cache_keys_change_with_rubric_version(monkeypatch):
    import advertised_eval_cache as ac
    import eval_cache as ec
    from app.matcher import prompt_rules

    brief = {"name": "X", "facts": [{"label": "Skills", "value": "finance"}]}
    a1, e1 = ac.hash_brief(brief), ec.hash_brief(brief)
    assert a1 == e1  # both pipelines still agree on "the same brief"
    monkeypatch.setattr(prompt_rules, "RUBRIC_VERSION", "test-bump")
    assert ac.hash_brief(brief) != a1
    assert ec.hash_brief(brief) != e1


def test_eval_bench_cases_are_well_formed():
    import json
    from pathlib import Path

    p = Path(__file__).resolve().parent.parent / "app" / "matcher" / "eval_bench" / "cases.json"
    data = json.loads(p.read_text(encoding="utf-8"))
    ids = [c["id"] for c in data["cases"]]
    assert len(ids) == len(set(ids))
    for c in data["cases"]:
        assert c["candidate"] in data["candidates"]
        if c.get("kind") == "charity":
            assert set(c["expect"]) <= {"min", "max", "evidence", "not_open"} and c["expect"]
            pages = c["charity"]["pages"]
            assert c["charity"]["charity_name"] and pages
            assert all(pg["url"].startswith("http") and pg["text"] for pg in pages)
        else:
            assert set(c["expect"]) <= {"min", "max"} and c["expect"]
            assert c["role"].get("role_title")


def test_eval_bench_charity_check_rules():
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app" / "matcher" / "eval_bench"))
    from run import check

    assert check(0, {"evidence": False}, evidence=False)
    assert not check(8, {"evidence": False}, evidence=True)
    assert check(8, {"evidence": True, "min": 7}, evidence=True)
    assert not check(5, {"evidence": True, "min": 7}, evidence=True)
    assert check(0, {"not_open": True}, evidence=False, closing=None)
    assert check(6, {"not_open": True}, evidence=True, closing="expired")
    assert not check(6, {"not_open": True}, evidence=True, closing="open")
    assert not check(None, {"max": 5})


# ---------- Models (3 Nov 2026) ----------

def test_default_models_and_overrides(monkeypatch):
    from app.matcher import prompt_rules as pr

    monkeypatch.delenv("SCORING_MODEL", raising=False)
    monkeypatch.delenv("FAST_MODEL", raising=False)
    assert pr.scoring_model() == "claude-sonnet-5-5"
    assert pr.fast_model() == "claude-haiku-5-5"
    monkeypatch.setenv("SCORING_MODEL", "claude-opus-5-5")
    assert pr.scoring_model() == "claude-opus-5-5"


def test_sonnet_5_5_cost_uses_its_own_cache_rates():
    from claude_evaluator import _calculate_cost_usd

    # 1M fresh in + 1M out + 1M cache write + 1M cache read
    cost = _calculate_cost_usd("claude-sonnet-5-5", 1_000_000, 1_000_000, 1_000_000, 1_000_000)
    assert round(cost, 4) == round(2.0 + 10.0 + 2.50 + 0.10, 4)
    # Older model keeps the multiplier-based rates.
    old = _calculate_cost_usd("claude-sonnet-4-6", 0, 0, 0, 1_000_000)
    assert round(old, 4) == 0.30


def test_cache_key_includes_scoring_model(monkeypatch):
    import advertised_eval_cache as ac

    brief = {"name": "X"}
    monkeypatch.setenv("SCORING_MODEL", "claude-sonnet-5-5")
    a = ac.hash_brief(brief)
    monkeypatch.setenv("SCORING_MODEL", "claude-opus-5-5")
    assert ac.hash_brief(brief) != a


# ---------- Geography second chance (3 Nov 2026) ----------

class _Usage:
    input_tokens = 100
    output_tokens = 5


def test_geo_second_chance_rescues_and_caches(tmp_path):
    import geo_second_chance as g

    cand = {"facts": [{"label": "Locations they want roles", "value": "London"}]}
    roles = [
        {"role_title": "Trustee", "location": "Croydon", "description": "Meets in Croydon."},
        {"role_title": "Trustee", "location": "Norwich", "description": "In person in Norwich."},
    ]
    calls = []

    def fake(prompt):
        calls.append(prompt)
        assert "London" in prompt and "[0] location: Croydon" in prompt
        return "[0]", _Usage()

    cache = tmp_path / "geo.sqlite"
    rescued, still = g.rescue(cand, roles, call=fake, cache_path=cache)
    assert [r["location"] for r in rescued] == ["Croydon"]
    assert [r["location"] for r in still] == ["Norwich"]
    # Second run is answered from the cache.
    rescued2, _ = g.rescue(cand, roles, call=lambda p: (_ for _ in ()).throw(AssertionError("no call")), cache_path=cache)
    assert [r["location"] for r in rescued2] == ["Croydon"]
    assert len(calls) == 1


def test_geo_second_chance_failure_keeps_rejections(tmp_path):
    import geo_second_chance as g

    def boom(prompt):
        raise RuntimeError("API down")

    roles = [{"location": "Leeds"}]
    rescued, still = g.rescue({"facts": []}, roles, call=boom, cache_path=tmp_path / "c.sqlite")
    assert rescued == [] and still == roles


def test_geo_second_chance_ignores_out_of_range_indices(tmp_path):
    import geo_second_chance as g

    rescued, still = g.rescue({"facts": []}, [{"location": "A"}], call=lambda p: ("[0, 7]", None), cache_path=tmp_path / "c.sqlite")
    assert len(rescued) == 1 and still == []
