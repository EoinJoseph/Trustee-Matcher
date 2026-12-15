"""cost_report.py groups spend by day, job and candidate (4 Nov 2026)."""

from datetime import datetime

from app.scripts import cost_report


def test_report_groups_spend():
    rows = [
        {"timestamp": "2026-11-04T09:10:00", "operation": "evaluate", "cost_usd": "10", "candidate_id": "tim"},
        {"timestamp": "2026-11-04T09:20:00", "operation": "advertised_evaluate", "cost_usd": "1", "candidate_id": "tim"},
        {"timestamp": "2026-11-03T05:00:00", "operation": "advertised_evaluate", "cost_usd": "2", "candidate_id": ""},
        {"timestamp": "2026-10-01T05:00:00", "operation": "evaluate", "cost_usd": "99", "candidate_id": "old"},
    ]
    out = cost_report.report(rows, days=3, now=datetime(2026, 11, 4, 12), names={"tim": "Tim"})
    assert "Charity websites (scoring)" in out and "Tim" in out
    assert "old" not in out  # outside the window
    gbp = lambda usd: f"£{usd * cost_report.USD_TO_GBP * cost_report.VAT:8.2f}"  # noqa: E731
    assert f"Total       {gbp(13)}" in out
