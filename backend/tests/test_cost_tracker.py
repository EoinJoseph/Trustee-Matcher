"""
Tests for cost_tracker — the helper that aggregates outputs/api_cost_log.csv
into the shapes the cost-tracker UI consumes.

All tests use a temp CSV path so the suite can't accidentally
miscount the real cost log.
"""

from datetime import datetime, timedelta
from pathlib import Path

import pytest
from cost_tracker import (
    USD_TO_GBP,
    now_iso,
    summarise_all,
    summarise_today,
    summarise_window,
)


@pytest.fixture
def temp_log(tmp_path: Path) -> Path:
    """A throwaway cost log for each test."""
    return tmp_path / "api_cost_log.csv"


def _write_log(path: Path, rows: list[dict]) -> None:
    """Write a tiny cost log with the schema the helper expects."""
    import csv
    cols = [
        "timestamp",
        "operation",
        "charity_name",
        "model",
        "input_tokens",
        "output_tokens",
        "cost_usd",
    ]
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow({c: r.get(c, "") for c in cols})


# -----------------------------------------------------------
# All-time totals
# -----------------------------------------------------------

class TestSummariseAll:

    def test_empty_log_returns_zeros(self, temp_log):
        # File doesn't exist at all — still returns a valid summary,
        # zeroed out. The frontend chip should never crash because
        # we haven't yet logged a single call.
        s = summarise_all(path=temp_log)
        assert s["calls"] == 0
        assert s["usd"] == 0.0
        assert s["gbp"] == 0.0

    def test_basic_aggregation(self, temp_log):
        _write_log(temp_log, [
            {
                "timestamp": "2026-05-01T10:00:00",
                "operation": "advertised_evaluate",
                "charity_name": "X",
                "model": "claude-sonnet-4-6",
                "input_tokens": "2500",
                "output_tokens": "400",
                "cost_usd": "0.0135",
            },
            {
                "timestamp": "2026-05-01T10:01:00",
                "operation": "advertised_evaluate",
                "charity_name": "Y",
                "model": "claude-sonnet-4-6",
                "input_tokens": "2400",
                "output_tokens": "380",
                "cost_usd": "0.0129",
            },
        ])
        s = summarise_all(path=temp_log)
        assert s["calls"] == 2
        assert s["usd"] == round(0.0135 + 0.0129, 4)

    def test_gbp_converts_via_constant(self, temp_log):
        # GBP is a display-only conversion. Pin the constant so a
        # future "let's do live FX" change is a deliberate decision,
        # not a quiet behaviour shift.
        _write_log(temp_log, [
            {
                "timestamp": "2026-05-01T10:00:00",
                "operation": "ping",
                "charity_name": "",
                "model": "claude-sonnet-4-6",
                "input_tokens": "10",
                "output_tokens": "5",
                "cost_usd": "1.00",
            },
        ])
        s = summarise_all(path=temp_log)
        assert s["usd"] == 1.0
        assert s["gbp"] == round(USD_TO_GBP, 4)

    def test_breaks_down_by_operation_and_model(self, temp_log):
        _write_log(temp_log, [
            {
                "timestamp": "2026-05-01T10:00:00",
                "operation": "advertised_evaluate",
                "model": "claude-sonnet-4-6",
                "cost_usd": "0.01",
            },
            {
                "timestamp": "2026-05-01T10:01:00",
                "operation": "evaluate",
                "model": "claude-sonnet-4-6",
                "cost_usd": "0.02",
            },
            {
                "timestamp": "2026-05-01T10:02:00",
                "operation": "triage",
                "model": "claude-haiku-4-5",
                "cost_usd": "0.001",
            },
        ])
        s = summarise_all(path=temp_log)
        assert s["by_operation"]["advertised_evaluate"]["calls"] == 1
        assert s["by_operation"]["evaluate"]["calls"] == 1
        assert s["by_operation"]["triage"]["calls"] == 1
        assert s["by_model"]["claude-sonnet-4-6"]["calls"] == 2
        assert s["by_model"]["claude-haiku-4-5"]["calls"] == 1


# -----------------------------------------------------------
# Today's totals
# -----------------------------------------------------------

class TestSummariseToday:

    def test_only_today_counts(self, temp_log):
        # Yesterday's row should be excluded; today's should count.
        # Inject `now` to make the test deterministic.
        now = datetime(2026, 5, 9, 14, 30, 0)
        yesterday = (now - timedelta(days=1)).isoformat(timespec="seconds")
        today = now.replace(hour=10).isoformat(timespec="seconds")

        _write_log(temp_log, [
            {
                "timestamp": yesterday,
                "operation": "advertised_evaluate",
                "model": "claude-sonnet-4-6",
                "cost_usd": "5.00",
            },
            {
                "timestamp": today,
                "operation": "advertised_evaluate",
                "model": "claude-sonnet-4-6",
                "cost_usd": "0.10",
            },
        ])
        s = summarise_today(path=temp_log, now=now)
        assert s["calls"] == 1
        assert s["usd"] == 0.10

    def test_midnight_boundary_is_inclusive(self, temp_log):
        # A row written at exactly today's midnight should count
        # (it's still today by any reasonable interpretation).
        now = datetime(2026, 5, 9, 14, 30, 0)
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        _write_log(temp_log, [
            {
                "timestamp": midnight.isoformat(timespec="seconds"),
                "operation": "advertised_evaluate",
                "model": "claude-sonnet-4-6",
                "cost_usd": "0.05",
            },
        ])
        s = summarise_today(path=temp_log, now=now)
        assert s["calls"] == 1


# -----------------------------------------------------------
# Window — used for per-run cost calculation
# -----------------------------------------------------------

class TestSummariseWindow:
    """The matcher snapshots the wall-clock time before scoring,
    then asks `summarise_window(since_iso)` after to compute that
    one run's spend. The window filter is the contract — pin the
    boundary behaviour here.
    """

    def test_only_after_since(self, temp_log):
        before = "2026-05-09T10:00:00"
        run_start = "2026-05-09T11:00:00"
        during = "2026-05-09T11:01:00"

        _write_log(temp_log, [
            {
                "timestamp": before,
                "operation": "advertised_evaluate",
                "model": "claude-sonnet-4-6",
                "cost_usd": "5.00",
            },
            {
                "timestamp": during,
                "operation": "advertised_evaluate",
                "model": "claude-sonnet-4-6",
                "cost_usd": "0.30",
            },
        ])
        s = summarise_window(run_start, path=temp_log)
        assert s["calls"] == 1
        assert s["usd"] == 0.30

    def test_garbage_since_returns_empty(self, temp_log):
        # If the snapshot ISO is malformed for some reason, fail
        # safe to "no spend" rather than crashing the run report.
        _write_log(temp_log, [
            {
                "timestamp": "2026-05-09T10:00:00",
                "operation": "x",
                "model": "y",
                "cost_usd": "1.00",
            },
        ])
        s = summarise_window("not an ISO timestamp", path=temp_log)
        assert s["calls"] == 0


def test_now_iso_round_trip(tmp_path):
    """`now_iso()` produces a string that summarise_window can parse.
    The matcher relies on this round-trip — a format mismatch would
    silently make every per-run cost return zero.
    """
    snapshot = now_iso()
    # Should be parseable by `datetime.fromisoformat` (the parser
    # used inside the helper). Any TypeError / ValueError here means
    # the contract is broken.
    datetime.fromisoformat(snapshot)
