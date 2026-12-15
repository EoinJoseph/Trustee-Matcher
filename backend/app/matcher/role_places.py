"""
Put a role on the map: turn its free-text location into a point
(11 Dec 2026, for the All roles map Jane Doe asked for).

No outside service: `data/uk_places.json` holds about 5,600 UK towns,
villages and London districts (from GeoNames, CC BY 4.0, via the
geonamescache package; places of 500+ people) plus about 120 counties,
council areas, nations and regions with approximate centres.

How a location is read, most precise first:

1. Split it on commas, semicolons, slashes, brackets and "and"/"or":
   "Camberwell, London, GB" -> camberwell, london, gb. The first piece
   that is a town wins (Camberwell beats London), then the first that
   is a county or region (`precision` "town" or "area").
2. Nothing? Look for a large town (50,000+ people) named anywhere in the
   location or the organisation's name ("Edinburgh International Book
   Festival" -> Edinburgh), then a county, nation or region ("across
   Scotland"). Big towns only, so ordinary words that are also villages
   ("Hope", "Street", "March") don't count.
3. Nothing? Use the region tag from role_tags.py, if any ("area").
4. Remote / UK-wide roles, and roles we can't place, get no point. The
   map counts them in a separate "No fixed place" box.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Optional

_DATA = Path(__file__).resolve().parent / "data" / "uk_places.json"

# Pieces that are never a place.
_NOISE = {
    "", "uk", "gb", "united kingdom", "great britain", "britain", "hybrid", "remote",
    "remote working", "home based", "online", "various", "multiple locations", "flexible",
    "nationwide", "national", "uk wide", "anywhere", "tbc", "n/a", "na", "other",
    "head office", "city centre", "town centre", "near", "based in",
}
_REMOTE_RE = re.compile(r"\b(remote|online|virtual|uk[\s-]wide|nationwide|anywhere|home[\s-]based)\b", re.I)
_SPLIT_RE = re.compile(r"[,;/|()\[\]]|\s+(?:and|or|&)\s+|\s+-\s+", re.I)
_BIG_TOWN = 50_000


def _key(text: str) -> str:
    text = re.sub(r"[-'’.]", " ", text.lower())
    text = re.sub(r"\b(city of|the|greater|central|near|nr|based in|in)\b", " ", text)
    return re.sub(r"\s+", " ", text).strip()


@lru_cache(maxsize=1)
def _places() -> tuple[dict, dict, list]:
    data = json.loads(_DATA.read_text(encoding="utf-8"))
    towns: dict = {}  # key -> [lat, lng, population, display name]
    for raw, v in data["towns"].items():
        k = _key(raw)
        if k and (k not in towns or v[2] > towns[k][2]):
            towns[k] = v
    areas = {_key(k): v for k, v in data["areas"].items()}  # key -> [lat, lng]
    big = sorted(
        ((k, v) for k, v in towns.items() if v[2] >= _BIG_TOWN),
        key=lambda kv: -len(kv[0]),  # "newcastle upon tyne" before "newcastle"
    )
    big_res = [(re.compile(rf"\b{re.escape(k)}\b"), k) for k, _ in big]
    return towns, areas, big_res


def _area_label(key: str) -> str:
    return " ".join(w if w in ("and", "of", "the") else w.capitalize() for w in key.split())


def place_for(
    location: str = "",
    charity: str = "",
    region: Optional[str] = None,
) -> Optional[dict]:
    """{"place", "lat", "lng", "precision"} or None (remote or unknown)."""
    towns, areas, big_res = _places()
    location = location or ""

    pieces = [_key(p) for p in _SPLIT_RE.split(location)]
    pieces = [p for p in pieces if p not in _NOISE and not p.isdigit()]
    for p in pieces:
        # "staines upon thames" is listed as "staines"; "x on sea" likewise.
        for cand in (p, re.sub(r"\s+(upon|on|in|under)\s+\w+$", "", p)):
            if cand in towns:
                lat, lng, _pop, name = towns[cand]
                # "Camberwell, London": say it's in London.
                if cand != "london" and "london" in pieces and name != "London":
                    name = f"{name}, London"
                return {"place": name, "lat": lat, "lng": lng, "precision": "town"}
    for p in pieces:
        if p in areas:
            lat, lng = areas[p]
            return {"place": _area_label(p), "lat": lat, "lng": lng, "precision": "area"}

    remote_only = bool(_REMOTE_RE.search(location)) and not pieces
    if not remote_only:
        haystack = _key(f"{location} {charity}")
        for rx, k in big_res:
            if rx.search(haystack):
                lat, lng, _pop, name = towns[k]
                return {"place": name, "lat": lat, "lng": lng, "precision": "town"}

        # A county, nation or region named anywhere ("across Scotland").
        for k in sorted(areas, key=len, reverse=True):
            if re.search(rf"\b{re.escape(k)}\b", haystack):
                lat, lng = areas[k]
                return {"place": _area_label(k), "lat": lat, "lng": lng, "precision": "area"}

    if region:
        k = _key(region)
        if k in areas:
            lat, lng = areas[k]
            return {"place": region, "lat": lat, "lng": lng, "precision": "area"}
    return None
