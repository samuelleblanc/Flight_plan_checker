"""Tests for rclone + email cron sync workflow."""

import json
from pathlib import Path
from types import SimpleNamespace

from flightplan_checker import cron_sync
from flightplan_checker.sample_data import create_sample_flight_plans


def test_cron_sync_matching_dedup_upload_and_email(tmp_path: Path, monkeypatch):
    xlsx_sample, _ = create_sample_flight_plans(tmp_path / "src")
    work_dir = tmp_path / "work"

    remote_items = [
        {"Path": "20261023_Friday_TPV/day+2/flight_plan.xlsx", "Size": 12345, "ModTime": "2026-10-21T10:00:00Z", "ID": "1"},
        # Should be ignored: _checked / _proposed / inside report subdir / wrong folder
        {"Path": "20261023_Friday_TPV/day+2/flight_plan_checked.xlsx", "Size": 123, "ModTime": "2026-10-21T10:05:00Z", "ID": "2"},
        {"Path": "20261023_Friday_TPV/day+2/flight_plan_proposed.xlsx", "Size": 123, "ModTime": "2026-10-21T10:05:00Z", "ID": "3"},
        {"Path": "20261023_Friday_TPV/day+2/flightplan_check_reports/other.xlsx", "Size": 123, "ModTime": "2026-10-21T10:05:00Z", "ID": "4"},
        {"Path": "archive/old.xlsx", "Size": 123, "ModTime": "2026-10-21T10:05:00Z", "ID": "5"},
    ]

    uploaded_calls = []
    mutt_calls = []

    def fake_run(cmd, capture_output=False, text=False, check=False, input=None, env=None):
        if cmd[0] == "mutt":
            mutt_calls.append((cmd, input))
            return SimpleNamespace(stdout="", returncode=0)
        if cmd[1] == "lsjson":
            return SimpleNamespace(stdout=json.dumps(remote_items), returncode=0)
        if cmd[1] == "copyto":
            dst = Path(cmd[-1])
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(xlsx_sample.read_bytes())
            return SimpleNamespace(stdout="", returncode=0)
        if cmd[1] == "copy":
            uploaded_calls.append((Path(cmd[-2]), cmd[-1]))
            return SimpleNamespace(stdout="", returncode=0)
        raise AssertionError(f"Unexpected command: {cmd}")

    monkeypatch.setattr(cron_sync.subprocess, "run", fake_run)

    cfg = cron_sync.CronSyncConfig(
        rclone_remote="gdrive:NURTURE_2027",
        work_dir=str(work_dir),
        email_enabled=True,
        email_backend="mutt",
        email_to=["pilot@example.com"],
        propose=True,
    )

    # First run processes the 1 matching file
    res1 = cron_sync.run_cron_sync(cfg)
    assert len(res1) == 1
    assert res1[0]["status"] == "PROCESSED"
    assert res1[0]["remote_report_dir"] == "gdrive:NURTURE_2027/20261023_Friday_TPV/day+2/flightplan_check_reports"
    assert len(uploaded_calls) == 1
    assert (uploaded_calls[0][0] / "flight_plan_proposed.xlsx").is_file()
    assert len(mutt_calls) == 1
    mutt_cmd, mutt_body = mutt_calls[0]
    assert "-s" in mutt_cmd and "-a" in mutt_cmd and "--" in mutt_cmd
    assert "pilot@example.com" in mutt_cmd
    assert "[FlightPlan Check:" in mutt_cmd[mutt_cmd.index("-s") + 1]
    assert "FLIGHT PLAN CHECK" in mutt_body

    # Second run with unchanged ModTime/Size does nothing
    res2 = cron_sync.run_cron_sync(cfg)
    assert res2 == []
