"""
Tests for stale_status_sweep — the boot-time orphan-status cleanup.

Each test builds a tiny temp project root with an `outputs/` folder,
plants status files representing different scenarios, runs the sweep,
and asserts the right ones flipped to "stale".
"""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from stale_status_sweep import sweep_once


def _plant(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


class TestSweepOnce:
    def test_no_outputs_dir_returns_zero(self, tmp_path):
        # Fresh install with no outputs/ yet — sweep is a no-op.
        assert sweep_once(tmp_path) == 0

    def test_empty_outputs_dir_returns_zero(self, tmp_path):
        (tmp_path / "outputs").mkdir()
        assert sweep_once(tmp_path) == 0

    def test_stale_unadvertised_marked_stale(self, tmp_path):
        now = datetime(2026, 5, 11, 12, 0, 0, tzinfo=timezone.utc)
        long_ago = (now - timedelta(minutes=30)).isoformat()
        path = tmp_path / "outputs" / "casey_match_run_status.json"
        _plant(path, {
            "candidate_id": "casey",
            "status": "scanning",
            "stage_label": "Scanning charities for trustee evidence",
            "updated_at": long_ago,
        })

        n = sweep_once(tmp_path, now=now)
        assert n == 1

        updated = _read(path)
        assert updated["status"] == "stale"
        assert "stale_after_seconds" in updated
        # Other fields preserved so a researcher can see what state
        # the dead run was in.
        assert updated["stage_label"] == "Scanning charities for trustee evidence"

    def test_stale_advertised_marked_stale(self, tmp_path):
        # The advertised side uses a different filename pattern;
        # sweep should pick it up too.
        now = datetime(2026, 5, 11, 12, 0, 0, tzinfo=timezone.utc)
        long_ago = (now - timedelta(minutes=30)).isoformat()
        path = tmp_path / "outputs" / "robin_advertised_run_status.json"
        _plant(path, {
            "candidate_id": "robin",
            "status": "matching",
            "updated_at": long_ago,
        })

        n = sweep_once(tmp_path, now=now)
        assert n == 1
        assert _read(path)["status"] == "stale"

    def test_global_advertised_swept_too(self, tmp_path):
        # global_advertised_run_status.json is a singleton, not a
        # per-candidate file. Sweep should still mark it stale if
        # it's orphaned.
        now = datetime(2026, 5, 11, 12, 0, 0, tzinfo=timezone.utc)
        long_ago = (now - timedelta(minutes=30)).isoformat()
        path = tmp_path / "outputs" / "global_advertised_run_status.json"
        _plant(path, {
            "status": "refreshing",
            "updated_at": long_ago,
        })

        n = sweep_once(tmp_path, now=now)
        assert n == 1
        assert _read(path)["status"] == "stale"

    def test_recent_running_status_left_alone(self, tmp_path):
        # An in-flight status that's only a few minutes old might
        # actually still be running (e.g. the API restarted while
        # a real matcher subprocess was alive). Leave it; the
        # status endpoint's own stale-age check covers later.
        now = datetime(2026, 5, 11, 12, 0, 0, tzinfo=timezone.utc)
        recent = (now - timedelta(minutes=2)).isoformat()
        path = tmp_path / "outputs" / "casey_match_run_status.json"
        _plant(path, {
            "candidate_id": "casey",
            "status": "scanning",
            "updated_at": recent,
        })

        n = sweep_once(tmp_path, now=now)
        assert n == 0
        assert _read(path)["status"] == "scanning"

    def test_completed_status_left_alone(self, tmp_path):
        # The whole point of the sweep is "in-flight statuses that
        # are stale". A completed status doesn't need marking.
        now = datetime(2026, 5, 11, 12, 0, 0, tzinfo=timezone.utc)
        long_ago = (now - timedelta(minutes=30)).isoformat()
        path = tmp_path / "outputs" / "casey_match_run_status.json"
        _plant(path, {
            "candidate_id": "casey",
            "status": "completed",
            "updated_at": long_ago,
        })

        n = sweep_once(tmp_path, now=now)
        assert n == 0
        assert _read(path)["status"] == "completed"

    def test_failed_status_left_alone(self, tmp_path):
        # Failed is a terminal state — sweep doesn't touch it.
        now = datetime(2026, 5, 11, 12, 0, 0, tzinfo=timezone.utc)
        long_ago = (now - timedelta(minutes=30)).isoformat()
        path = tmp_path / "outputs" / "casey_match_run_status.json"
        _plant(path, {
            "candidate_id": "casey",
            "status": "failed",
            "error": "matcher crashed",
            "updated_at": long_ago,
        })

        n = sweep_once(tmp_path, now=now)
        assert n == 0
        assert _read(path)["status"] == "failed"

    def test_missing_timestamp_left_alone(self, tmp_path):
        # If we can't tell how old the file is, can't tell if it's
        # stale. Leave alone rather than guess.
        now = datetime(2026, 5, 11, 12, 0, 0, tzinfo=timezone.utc)
        path = tmp_path / "outputs" / "casey_match_run_status.json"
        _plant(path, {
            "candidate_id": "casey",
            "status": "scanning",
            # no updated_at, no started_at
        })

        n = sweep_once(tmp_path, now=now)
        assert n == 0

    def test_corrupt_json_skipped_gracefully(self, tmp_path):
        # A broken file shouldn't crash the boot — just skip it.
        outputs = tmp_path / "outputs"
        outputs.mkdir()
        (outputs / "casey_match_run_status.json").write_text("{ broken json")

        n = sweep_once(tmp_path)
        assert n == 0

    def test_multiple_files_swept(self, tmp_path):
        # Sweep should walk every status file and update each
        # independently.
        now = datetime(2026, 5, 11, 12, 0, 0, tzinfo=timezone.utc)
        long_ago = (now - timedelta(minutes=30)).isoformat()

        _plant(tmp_path / "outputs" / "casey_match_run_status.json", {
            "status": "scanning", "updated_at": long_ago,
        })
        _plant(tmp_path / "outputs" / "robin_match_run_status.json", {
            "status": "filtering", "updated_at": long_ago,
        })
        _plant(tmp_path / "outputs" / "robin_advertised_run_status.json", {
            "status": "matching", "updated_at": long_ago,
        })

        n = sweep_once(tmp_path, now=now)
        assert n == 3
