"""Typical charity-websites run cost from the cost log (11 Nov 2026)."""



def test_typical_charity_run_cost(monkeypatch):
    import cost_tracker

    rows = [
        {"timestamp": "2026-11-05T10:00:00", "operation": "evaluate", "cost_usd": "3.0", "candidate_id": "a"},
        {"timestamp": "2026-11-05T10:05:00", "operation": "triage", "cost_usd": "1.0", "candidate_id": "a"},
        {"timestamp": "2026-11-06T10:00:00", "operation": "evaluate", "cost_usd": "6.0", "candidate_id": "b"},
        {"timestamp": "2026-11-07T10:00:00", "operation": "evaluate", "cost_usd": "2.0", "candidate_id": "c"},
        {"timestamp": "2026-11-07T05:00:00", "operation": "advertised_evaluate", "cost_usd": "9.0", "candidate_id": "c"},
        {"timestamp": "2026-10-01T10:00:00", "operation": "evaluate", "cost_usd": "50", "candidate_id": ""},
    ]
    monkeypatch.setattr(cost_tracker, "_read_rows", lambda path=None: rows)
    assert cost_tracker.typical_charity_run_usd() == 4.0  # runs: a=4, b=6, c=2 → median 4
    monkeypatch.setattr(cost_tracker, "_read_rows", lambda path=None: [])
    assert cost_tracker.typical_charity_run_usd() is None
