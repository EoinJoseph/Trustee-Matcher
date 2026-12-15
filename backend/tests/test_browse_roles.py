"""GET /api/roles lists every collected role, filterable (11 Nov 2026)."""

import csv

from app.api import sources
from app.core.auth import make_session_token
from app.main import app
from fastapi.testclient import TestClient


def test_browse_roles(tmp_path, monkeypatch, db_session):
    monkeypatch.setattr(sources, "_OUTPUTS_DIR", tmp_path)
    with (tmp_path / "reach_trustee_roles.csv").open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["role_title", "charity_name", "location", "role_url", "description", "scraped_at"])
        w.writeheader()
        w.writerow({"role_title": "Trustee (HR)", "charity_name": "Coach Core", "location": "London",
                    "role_url": "https://x/1", "description": "We need HR experience.", "scraped_at": "2026-11-11"})
        w.writerow({"role_title": "Treasurer", "charity_name": "Food Bank", "location": "Leeds",
                    "role_url": "https://x/2", "description": "", "scraped_at": "2026-11-11"})
    c = TestClient(app)
    c.cookies.set("tm_session", make_session_token("jane.doe@trustees-unlimited.co.uk"))
    body = c.get("/api/roles").json()
    assert body["total"] == 2
    reach = [s for s in body["sources"] if s["source_key"] == "reach_scraper.py"][0]
    assert reach["count"] == 2
    assert [r["role_title"] for r in c.get("/api/roles?q=hr").json()["roles"]] == ["Trustee (HR)"]
    assert c.get("/api/roles?source=odgers_scraper.py").json()["total"] == 0


def test_roles_carry_filter_tags(tmp_path, monkeypatch, db_session):
    """1 Dec 2026: Jane Doe filters All roles by type, cause, skill, region and pay."""
    import json
    import sqlite3

    monkeypatch.setattr(sources, "_OUTPUTS_DIR", tmp_path)
    sources._TAG_CACHE["key"] = None
    with (tmp_path / "reach_trustee_roles.csv").open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["role_title", "charity_name", "location", "role_url", "description", "salary"])
        w.writeheader()
        w.writerow({"role_title": "Trustee (HR)", "charity_name": "Coach Core", "location": "London",
                    "role_url": "https://x/1", "description": "Sport for young people.", "salary": "Voluntary"})
        w.writerow({"role_title": "Chair", "charity_name": "Royal Devon NHS Foundation Trust", "location": "Devon",
                    "role_url": "https://x/2", "description": "", "salary": "£55,500 per annum"})
    # The full advert (already read by the matcher) adds skills the teaser lacks.
    conn = sqlite3.connect(tmp_path / "advert_text_cache.sqlite")
    conn.execute("CREATE TABLE advert (url TEXT PRIMARY KEY, fetched_at REAL, payload TEXT)")
    conn.execute("INSERT INTO advert VALUES (?, ?, ?)",
                 ("https://x/1", 0, json.dumps({"text": "We want a trustee with HR and safeguarding experience.", "packs": []})))
    conn.commit()
    conn.close()

    c = TestClient(app)
    c.cookies.set("tm_session", make_session_token("jane.doe@trustees-unlimited.co.uk"))
    roles = {r["role_title"]: r for r in c.get("/api/roles").json()["roles"]}
    hr = roles["Trustee (HR)"]
    assert hr["role_type"] == "Trustee or board member"
    assert {"Children and young people", "Sport and recreation"} <= set(hr["causes"])
    assert {"HR and people", "Safeguarding"} <= set(hr["skills"])
    assert hr["regions"] == ["London"] and hr["pay"] == "unpaid"
    chair = roles["Chair"]
    assert chair["role_type"] == "Chair or vice chair"
    assert chair["regions"] == ["South West"] and chair["pay"] == "paid"
    assert "Public bodies and NHS boards" in chair["causes"]


def test_closed_roles_and_stale_sources_are_left_out(tmp_path, monkeypatch, db_session):
    """1 Dec 2026: an old Starfish role "closing 27 Nov" topped the list."""
    import os
    import time
    from datetime import date, timedelta

    monkeypatch.setattr(sources, "_OUTPUTS_DIR", tmp_path)
    sources._TAG_CACHE["key"] = None
    past = (date.today() - timedelta(days=4))
    future = (date.today() + timedelta(days=20))
    with (tmp_path / "reach_trustee_roles.csv").open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["role_title", "role_url", "closing_date"])
        w.writeheader()
        w.writerow({"role_title": "Closed ISO", "role_url": "https://x/1", "closing_date": past.isoformat()})
        w.writerow({"role_title": "Closed no year", "role_url": "https://x/2", "closing_date": past.strftime("%-d %b")})
        w.writerow({"role_title": "Open", "role_url": "https://x/3", "closing_date": future.isoformat()})
        w.writerow({"role_title": "Rolling", "role_url": "https://x/4", "closing_date": "Rolling"})
    old = tmp_path / "ncvo_trustee_roles.csv"
    with old.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["role_title", "role_url"])
        w.writeheader()
        w.writerow({"role_title": "From a dead source", "role_url": "https://y/1"})
    month_ago = time.time() - 30 * 86400
    os.utime(old, (month_ago, month_ago))

    c = TestClient(app)
    c.cookies.set("tm_session", make_session_token("jane.doe@trustees-unlimited.co.uk"))
    body = c.get("/api/roles").json()
    assert sorted(r["role_title"] for r in body["roles"]) == ["Open", "Rolling"]
    ncvo = [s for s in body["sources"] if s["source_key"] == "ncvo_scraper.py"][0]
    assert ncvo["is_stale"] and ncvo["count"] == 0


def test_newest_first_seen(tmp_path, monkeypatch, db_session):
    """3 Dec 2026: Jane Doe sorts All roles by Newest. Roles listed when
    tracking began have no first_seen; a role that appears later does."""
    import time as _time

    from role_first_seen import record_all

    monkeypatch.setattr(sources, "_OUTPUTS_DIR", tmp_path)
    sources._TAG_CACHE["key"] = None
    path = tmp_path / "reach_trustee_roles.csv"

    def write(rows):
        with path.open("w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=["role_title", "role_url"])
            w.writeheader()
            for t, u in rows:
                w.writerow({"role_title": t, "role_url": u})

    c = TestClient(app)
    c.cookies.set("tm_session", make_session_token("jane.doe@trustees-unlimited.co.uk"))
    write([("Old one", "https://x/1")])
    assert c.get("/api/roles").json()["roles"][0]["first_seen"] is None  # baseline

    write([("Old one", "https://x/1"), ("New one", "https://x/2")])
    roles = {r["role_title"]: r for r in c.get("/api/roles").json()["roles"]}
    assert roles["Old one"]["first_seen"] is None
    assert roles["New one"]["first_seen"] is not None

    # The refresh's own call stamps new roles too, and never restamps.
    n = record_all([("reach_scraper.py", [{"role_title": "Later", "role_url": "https://x/3"},
                                          {"role_title": "New one", "role_url": "https://x/2"}])],
                   path=tmp_path / "role_first_seen.sqlite", now=_time.time())
    assert n == 1


def test_role_places():
    """Map points (11 Dec 2026): most specific piece wins; remote has none."""
    from role_places import place_for

    assert place_for("Camberwell, London, GB")["place"] == "Camberwell, London"
    assert place_for("Hampshire")["precision"] == "area"
    assert place_for("Staines upon Thames, Surrey")["place"] == "Staines"
    assert place_for("", "Edinburgh International Book Festival")["place"] == "Edinburgh"
    assert place_for("Various locations across Scotland")["place"] == "Scotland"
    assert place_for("Remote") is None
    assert place_for("UK-wide") is None
    assert place_for("", "Hope for the Future") is None  # small village names don't count
    assert place_for("", "", "North West")["place"] == "North West"
