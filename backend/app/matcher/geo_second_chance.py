"""
Second-chance location check for roles the keyword geography filter
rejected (3 Nov 2026).

Why
---

`_passes_geography` keeps a role only if its location text contains one
of the candidate's place keywords. Those keywords come from an LLM
expansion of the brief, so they miss boroughs, districts and postcodes
(a London candidate's keywords rarely include "Croydon" or "SE1"). The
rejection was silent: the role never reached the scorer and the
researcher never knew it existed.

What
----

Rejected roles get one cheap look from the fast model (Haiku 5.5): "could
this candidate realistically attend?" It's batched (up to 40 roles a call)
and cached per (candidate locations, role location + description), so a
daily refresh only pays for genuinely new roles. Anything it lets
through goes on to full scoring, where the geography cap in
`prompt_rules.GEOGRAPHY_RULE` keeps the score honest. It's lenient on
purpose: when unsure it says yes, because a false yes costs one scoring
call and a false no loses a role.

Only runs in live mode. Mock mode and tests keep the old behaviour.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from pathlib import Path
from typing import Callable, Optional

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent.parent
CACHE_PATH = _PROJECT_ROOT / "outputs" / "geo_check_cache.sqlite"
BATCH_SIZE = 40
_DESC_CHARS = 400

_LOCATION_LABEL_RE = re.compile(r"locat|lives|travel|where|geograph|region|based", re.I)


def candidate_locations_text(candidate: dict) -> str:
    """The candidate's own words about where they want roles."""
    bits: list[str] = []
    for f in candidate.get("facts") or []:
        if isinstance(f, dict) and _LOCATION_LABEL_RE.search(f.get("label") or "") and (f.get("value") or "").strip():
            bits.append(f"{f['label']}: {f['value'].strip()}")
    home = candidate.get("home_location") or {}
    if isinstance(home, dict):
        place = ", ".join(str(home[k]) for k in ("town", "region", "country") if home.get(k))
        if place:
            bits.append(f"Lives: {place}")
    geo = candidate.get("geography") or {}
    if isinstance(geo, dict):
        if geo.get("primary"):
            bits.append(f"Primary geography: {geo['primary']}")
        travel = geo.get("willing_to_travel_to") or []
        if travel:
            bits.append("Willing to travel to: " + ", ".join(str(t) for t in travel))
    return "\n".join(bits)


def _role_key(role: dict) -> str:
    text = f"{role.get('location') or ''}|{(role.get('description') or '')[:_DESC_CHARS]}"
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def _open_cache(path: Path) -> Optional[sqlite3.Connection]:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path)
        conn.execute(
            "CREATE TABLE IF NOT EXISTS geo_check (geo_hash TEXT, role_hash TEXT, model TEXT, "
            "ok INTEGER, PRIMARY KEY (geo_hash, role_hash, model))"
        )
        return conn
    except sqlite3.Error:
        return None


def build_prompt(locations: str, roles: list[dict]) -> str:
    lines = []
    for i, r in enumerate(roles):
        desc = re.sub(r"\s+", " ", (r.get("description") or ""))[:_DESC_CHARS]
        lines.append(f"[{i}] location: {r.get('location') or '(not given)'} | {desc}")
    return (
        "You check whether UK charity trustee roles are within reach of a candidate.\n\n"
        f"Where the candidate wants roles:\n{locations or '(not stated)'}\n\n"
        "A role is within reach if ANY of these is true:\n"
        "- it meets in a place the candidate named, or inside it (a London borough, district or postcode is London; a town is inside its county or region)\n"
        "- remote, online, virtual or hybrid attendance is mentioned\n"
        "- the candidate said UK-wide, anywhere, national or remote\n"
        "- the location is unclear or not given\n"
        "It is NOT within reach only if it clearly meets in person somewhere the candidate did not name.\n"
        "When unsure, count it as within reach.\n\n"
        "Roles:\n" + "\n".join(lines) + "\n\n"
        'Reply with ONLY a JSON array of the bracketed numbers that are within reach, e.g. [0, 3, 4]. Use [] if none.'
    )


def _parse_indices(text: str, n: int) -> Optional[set[int]]:
    m = re.search(r"\[[\d,\s]*\]", text or "")
    if not m:
        return None
    try:
        vals = json.loads(m.group(0))
    except ValueError:
        return None
    return {int(v) for v in vals if isinstance(v, int) and 0 <= v < n}


def _default_call(prompt: str) -> tuple[str, object]:
    from advertised_evaluator import _get_api_key  # type: ignore
    from anthropic import Anthropic
    from app.matcher.prompt_rules import fast_model

    client = Anthropic(api_key=_get_api_key())
    resp = client.messages.create(
        model=fast_model(),
        max_tokens=400,
        messages=[{"role": "user", "content": prompt}],
        timeout=60,
    )
    text = "".join(getattr(b, "text", "") for b in resp.content)
    return text, resp.usage


def rescue(
    candidate: dict,
    rejected: list[dict],
    *,
    call: Optional[Callable[[str], tuple[str, object]]] = None,
    cache_path: Path = CACHE_PATH,
) -> tuple[list[dict], list[dict]]:
    """Split geography-rejected roles into (rescued, still_rejected).

    Never raises: on any API failure the batch stays rejected, which is
    exactly the behaviour before this module existed.
    """
    if not rejected:
        return [], []
    from app.matcher.prompt_rules import fast_model

    model = fast_model()
    locations = candidate_locations_text(candidate)
    geo_hash = hashlib.sha1(locations.encode("utf-8")).hexdigest()
    call = call or _default_call

    conn = _open_cache(cache_path)
    decided: dict[int, bool] = {}
    if conn is not None:
        for i, role in enumerate(rejected):
            row = conn.execute(
                "SELECT ok FROM geo_check WHERE geo_hash=? AND role_hash=? AND model=?",
                (geo_hash, _role_key(role), model),
            ).fetchone()
            if row is not None:
                decided[i] = bool(row[0])

    todo = [i for i in range(len(rejected)) if i not in decided]
    for start in range(0, len(todo), BATCH_SIZE):
        batch_idx = todo[start:start + BATCH_SIZE]
        batch = [rejected[i] for i in batch_idx]
        try:
            text, usage = call(build_prompt(locations, batch))
            picked = _parse_indices(text, len(batch))
        except Exception as exc:  # noqa: BLE001
            print(f"  geo second-chance: batch failed ({type(exc).__name__}: {exc}); keeping rejections")
            continue
        if usage is not None:
            try:
                from claude_evaluator import _log_api_call  # type: ignore

                _log_api_call(
                    operation="geo_check",
                    charity_name=f"{len(batch)} roles",
                    model=model,
                    input_tokens=getattr(usage, "input_tokens", 0) or 0,
                    output_tokens=getattr(usage, "output_tokens", 0) or 0,
                )
            except Exception:  # noqa: BLE001
                pass
        if picked is None:
            print("  geo second-chance: unreadable reply; keeping rejections for this batch")
            continue
        for j, i in enumerate(batch_idx):
            decided[i] = j in picked
            if conn is not None:
                conn.execute(
                    "INSERT OR REPLACE INTO geo_check VALUES (?, ?, ?, ?)",
                    (geo_hash, _role_key(rejected[i]), model, int(decided[i])),
                )
    if conn is not None:
        conn.commit()
        conn.close()

    rescued = [r for i, r in enumerate(rejected) if decided.get(i)]
    still = [r for i, r in enumerate(rejected) if not decided.get(i)]
    return rescued, still
