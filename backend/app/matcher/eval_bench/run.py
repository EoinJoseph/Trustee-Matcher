"""
Known-answer test bench for both scorers: recruiter-website roles and
(since 11 Nov 2026) charity websites. A case with "kind": "charity"
gives the scanned website pages instead of a role; its expectation can
also say whether the pages count as evidence of a vacancy
("evidence": true/false) and that a past closing date must not come
through as open ("not_open": true). A charity page with no evidence scores 0.

    python backend/app/matcher/eval_bench/run.py                # live Sonnet, every case once
    python backend/app/matcher/eval_bench/run.py --repeat 3     # each case 3x (checks consistency)
    python backend/app/matcher/eval_bench/run.py --mode mock    # free plumbing check
    python backend/app/matcher/eval_bench/run.py --only norwich

Live mode needs ANTHROPIC_API_KEY, so run it on the server:

    fly ssh console -a step-on-board-api -C "python backend/app/matcher/eval_bench/run.py"

Costs about £0.01 a case per repeat. Exit code 1 if any case fails, so
it can gate a deploy. Add a case to cases.json whenever a researcher
flags a wrong match.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent.parent))  # backend/, for app.*

from advertised_evaluator import evaluate_role  # noqa: E402


def check(score, expect, *, evidence=None, closing=None) -> bool:
    if "evidence" in expect and evidence is not None and bool(evidence) != bool(expect["evidence"]):
        return False
    # "not_open": a vacancy whose closing date has passed must not come
    # through as open. Passes if the pages aren't evidence at all.
    if expect.get("not_open") and evidence and closing == "open":
        return False
    if score is None:
        return "min" not in expect and "max" not in expect
    if "max" in expect and score > expect["max"]:
        return False
    if "min" in expect and score < expect["min"]:
        return False
    return True


def run_charity(brief: dict, charity: dict, mode: str):
    """Score one charity case through the charity-websites evaluator.
    Returns (score, has_evidence, closing_status, rationale)."""
    from claude_evaluator import evaluate_charity
    from date_utils import classify_closing_status
    from website_scanner import CharityScanResult, FetchResult

    pages = [
        FetchResult(url=pg["url"], final_url=pg["url"], status_code=200, text=pg["text"], error=None)
        for pg in charity["pages"]
    ]
    scan = CharityScanResult(homepage_url=pages[0].url, homepage=pages[0], subpages=pages[1:])
    res = evaluate_charity(brief, charity["charity_name"], scan, mode=mode)
    score = (res.match_score or 0) if res.has_evidence else 0
    closing = classify_closing_status(res.closing_date) if res.closing_date else None
    why = res.match_rationale if res.has_evidence else res.reason_no_evidence
    return score, res.has_evidence, closing, why


def describe(expect: dict) -> str:
    bits = []
    if "evidence" in expect:
        bits.append("ev" if expect["evidence"] else "no-ev")
    if expect.get("not_open"):
        bits.append("not-open")
    if "max" in expect:
        bits.append("≤" + str(expect["max"]))
    if "min" in expect:
        bits.append("≥" + str(expect["min"]))
    return " ".join(bits)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mode", default="live", choices=["live", "mock"])
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--only", default="", help="run cases whose id contains this text")
    ap.add_argument("--cases", default=str(HERE / "cases.json"))
    ap.add_argument("--include-pending", action="store_true",
                    help="also run cases marked 'pending' (waiting on a decision); they never fail the run")
    args = ap.parse_args(argv)

    data = json.loads(Path(args.cases).read_text(encoding="utf-8"))
    cands = data["candidates"]
    cases = [c for c in data["cases"] if args.only in c["id"]]
    pending = [c for c in cases if c.get("pending")]
    if not args.include_pending:
        cases = [c for c in cases if not c.get("pending")]

    failures = 0
    print(f"{'case':<34} {'expect':<12} scores")
    print("-" * 80)
    for case in cases:
        brief = {**cands[case["candidate"]], "id": case["candidate"]}
        scores, oks, why = [], [], ""
        for _ in range(max(1, args.repeat)):
            try:
                if case.get("kind") == "charity":
                    s, ev, closing, why = run_charity(brief, case["charity"], args.mode)
                    scores.append(s if ev else "no-ev")
                    oks.append(check(s, case["expect"], evidence=ev, closing=closing))
                else:
                    res = evaluate_role(brief, case["role"], mode=args.mode)
                    why = res.match_rationale
                    scores.append(res.match_score)
                    oks.append(check(res.match_score, case["expect"]))
            except Exception as exc:  # noqa: BLE001 — one bad case must not stop the run
                scores.append(None)
                oks.append(False)
                print(f"    error on {case['id']}: {type(exc).__name__}: {str(exc)[:200]}")
        ok = all(oks)
        is_pending = bool(case.get("pending"))
        if not is_pending:
            failures += 0 if ok else 1
        mark = ("PASS" if ok else "FAIL") + (" (pending)" if is_pending else "")
        print(f"{case['id']:<34} {describe(case['expect']):<12} {', '.join(str(s) for s in scores):<14} {mark}")
        if not ok:
            print(f"    rationale: {(why or '')[:220]}")
    print("-" * 80)
    gated = [c for c in cases if not c.get("pending")]
    print(f"{len(gated) - failures}/{len(gated)} cases passed ({args.mode}, repeat {args.repeat}).")
    if pending and not args.include_pending:
        print(f"{len(pending)} pending case(s) skipped, waiting on a decision. See --include-pending.")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
