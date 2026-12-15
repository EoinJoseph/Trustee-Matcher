"""
Compare two matches CSVs side-by-side.

Built specifically for the cascade-vs-full-Sonnet A/B test, but
generally useful any time we want to know "did this change to the
matcher silently drop some top picks?"

Usage:
    python compare_matches.py BASELINE.csv VARIANT.csv [--top N]

Prints:
- Top N picks from each file, side by side, sorted by match_score.
- Diff summary: how many of the baseline's top N are present in the
  variant's top N (and vice versa); any "lost" charities (top N in
  baseline but not in variant); any "gained" charities (top N in
  variant but absent or lower-ranked in baseline).
- Score-on-score table for the union of both top N lists, so you can
  see when the same charity was scored differently between runs.

Both CSVs must have the columns produced by match_charities.py:
charity_name, match_score, registered_charity_number, has_evidence.
Rows where has_evidence is empty / "False" are ignored — we only
compare actual matches, not the filtered-out charities.
"""

from __future__ import annotations

import argparse
import csv
from pathlib import Path
from typing import Optional


def _truthy(value: Optional[str]) -> bool:
    """CSV booleans come back as strings — handle the obvious shapes."""
    if value is None:
        return False
    return str(value).strip().lower() in {"true", "1", "yes", "y"}


def load_evidence_rows(path: Path) -> list[dict]:
    """Return only rows with has_evidence=True, sorted by match_score desc.

    A missing or unparseable score sinks the row to the bottom.
    """
    rows: list[dict] = []
    with path.open(encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            if not _truthy(row.get("has_evidence")):
                continue
            try:
                row["_score_int"] = int(row.get("match_score") or 0)
            except (ValueError, TypeError):
                row["_score_int"] = 0
            rows.append(row)

    rows.sort(key=lambda r: r["_score_int"], reverse=True)
    return rows


def _key(row: dict) -> str:
    """Stable identity key — registered_charity_number when available,
    falling back to charity_name so the diff still works on rows that
    somehow lost their number.
    """
    return (row.get("registered_charity_number") or row.get("charity_name") or "").strip()


def _short(row: dict) -> str:
    """One-line label for the side-by-side print."""
    name = (row.get("charity_name") or "?").strip()
    score = row.get("_score_int", 0)
    return f"{score:>2}  {name[:55]}"


def print_side_by_side(
    baseline: list[dict],
    variant: list[dict],
    top_n: int,
    baseline_name: str,
    variant_name: str,
) -> None:
    print(f"\nTop {top_n} by match_score, {baseline_name}  vs  {variant_name}")
    print("-" * 130)
    print(f"{'#':>3}  {baseline_name[:60]:<60}     {variant_name[:60]:<60}")
    print("-" * 130)
    for i in range(top_n):
        b = _short(baseline[i]) if i < len(baseline) else "(no row)"
        v = _short(variant[i]) if i < len(variant) else "(no row)"
        print(f"{i + 1:>3}  {b:<60}     {v:<60}")


def print_diff_summary(
    baseline: list[dict],
    variant: list[dict],
    top_n: int,
    baseline_name: str,
    variant_name: str,
) -> None:
    base_top = baseline[:top_n]
    var_top = variant[:top_n]
    base_keys = {_key(r) for r in base_top}
    var_keys = {_key(r) for r in var_top}

    overlap = base_keys & var_keys
    lost = base_keys - var_keys      # in baseline top N, missing from variant top N
    gained = var_keys - base_keys    # in variant top N, missing from baseline top N

    print(f"\nOverlap on top {top_n}: {len(overlap)} / {top_n}")
    print(f"Lost   (in {baseline_name} top {top_n}, missing from {variant_name} top {top_n}): {len(lost)}")
    print(f"Gained (in {variant_name} top {top_n}, missing from {baseline_name} top {top_n}): {len(gained)}")

    if lost:
        print(f"\n  Lost charities — present at top in {baseline_name} but not {variant_name}:")
        for r in base_top:
            if _key(r) in lost:
                # Was it scored at all in the variant? Look it up.
                in_variant = next((v for v in variant if _key(v) == _key(r)), None)
                if in_variant is None:
                    note = "not scored in variant (filtered out at Stage 1 or 2)"
                else:
                    note = f"scored {in_variant['_score_int']} in variant (rank ~{variant.index(in_variant) + 1})"
                print(f"    [{r['_score_int']}] {r['charity_name']:<50} — {note}")

    if gained:
        print(f"\n  Gained charities — top in {variant_name} but not in {baseline_name}'s top {top_n}:")
        for r in var_top:
            if _key(r) in gained:
                in_baseline = next((b for b in baseline if _key(b) == _key(r)), None)
                if in_baseline is None:
                    note = "not present in baseline"
                else:
                    note = f"scored {in_baseline['_score_int']} in baseline (rank ~{baseline.index(in_baseline) + 1})"
                print(f"    [{r['_score_int']}] {r['charity_name']:<50} — {note}")


def print_score_on_score(
    baseline: list[dict],
    variant: list[dict],
    top_n: int,
    baseline_name: str,
    variant_name: str,
) -> None:
    """For the UNION of both top N lists, show score-here vs score-there."""
    base_top = baseline[:top_n]
    var_top = variant[:top_n]
    union_keys: list[str] = []
    seen: set[str] = set()
    for r in base_top + var_top:
        k = _key(r)
        if k and k not in seen:
            seen.add(k)
            union_keys.append(k)

    base_by_key = {_key(r): r for r in baseline}
    var_by_key = {_key(r): r for r in variant}

    print(f"\nScore-on-score (union of top {top_n} from both lists):")
    print(f"{'charity':<55}  {baseline_name[:18]:>18}  {variant_name[:18]:>18}  delta")
    print("-" * 110)
    for k in union_keys:
        b = base_by_key.get(k)
        v = var_by_key.get(k)
        name = ((b or v or {}).get("charity_name") or "?")[:55]
        b_s = b["_score_int"] if b else None
        v_s = v["_score_int"] if v else None
        b_str = f"{b_s}" if b_s is not None else "—"
        v_str = f"{v_s}" if v_s is not None else "—"
        if b_s is not None and v_s is not None:
            delta = v_s - b_s
            d_str = f"{'+' if delta > 0 else ''}{delta}"
        else:
            d_str = ""
        print(f"{name:<55}  {b_str:>18}  {v_str:>18}  {d_str}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Diff two matches CSVs (baseline vs variant)."
    )
    parser.add_argument("baseline", type=Path, help="Baseline matches CSV (e.g. full-Sonnet run).")
    parser.add_argument("variant", type=Path, help="Variant matches CSV (e.g. cascade run).")
    parser.add_argument(
        "--top",
        type=int,
        default=10,
        help="How many top-ranked rows to compare. Default: 10.",
    )
    args = parser.parse_args()

    if not args.baseline.exists():
        raise SystemExit(f"Baseline CSV not found: {args.baseline}")
    if not args.variant.exists():
        raise SystemExit(f"Variant CSV not found: {args.variant}")

    baseline = load_evidence_rows(args.baseline)
    variant = load_evidence_rows(args.variant)

    print(f"Baseline: {args.baseline.name} — {len(baseline)} evidence rows")
    print(f"Variant:  {args.variant.name} — {len(variant)} evidence rows")

    print_side_by_side(baseline, variant, args.top, args.baseline.name, args.variant.name)
    print_diff_summary(baseline, variant, args.top, args.baseline.name, args.variant.name)
    print_score_on_score(baseline, variant, args.top, args.baseline.name, args.variant.name)


if __name__ == "__main__":
    main()
