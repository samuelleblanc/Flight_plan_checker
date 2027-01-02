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


def test_rclone_space_normalization_and_rate_limit_flags(tmp_path: Path, monkeypatch):
    captured_cmds = []

    def fake_run(cmd, capture_output=False, text=False, check=False):
        captured_cmds.append(cmd)
        return SimpleNamespace(stdout="[]", returncode=0)

    monkeypatch.setattr(cron_sync.subprocess, "run", fake_run)

    cfg = cron_sync.CronSyncConfig(
        rclone_remote=r"gdrive:NURTURE/2027\ Deployment/Flight\ Planning/",
        work_dir=str(tmp_path / "work"),
        tpslimit=2.0,
        tpslimit_burst=2,
        fast_list=True,
        max_depth=3,
        recent_days=7,
    )
    items = cron_sync.list_remote_xlsx(cfg)
    assert items == []
    assert len(captured_cmds) == 1
    cmd = captured_cmds[0]
    assert cmd[1] == "lsjson"
    assert "--tpslimit" in cmd and "2.0" in cmd
    assert "--fast-list" in cmd
    assert "--max-depth" in cmd and "3" in cmd
    assert "--exclude" in cmd and "*_proposed.xlsx" in cmd
    assert "--max-age" in cmd and "7d" in cmd
    assert cmd[-1] == "gdrive:NURTURE/2027 Deployment/Flight Planning"


def test_rclone_rate_limit_retry_backoff(tmp_path: Path, monkeypatch):
    import subprocess as sp

    calls = {"n": 0}
    sleeps = []

    def fake_run(cmd, capture_output=False, text=False, check=False):
        calls["n"] += 1
        if calls["n"] < 3:
            raise sp.CalledProcessError(1, cmd, stderr="googleapi: Error 429: rateLimitExceeded")
        return SimpleNamespace(
            stdout=json.dumps([
                {"Path": "20261023_Friday_TPV/day+1/test.xlsx", "Size": 100, "ModTime": "2026-10-21T10:00:00Z", "ID": "abc"}
            ]),
            returncode=0,
        )

    monkeypatch.setattr(cron_sync.subprocess, "run", fake_run)
    monkeypatch.setattr(cron_sync.time, "sleep", lambda s: sleeps.append(s))

    cfg = cron_sync.CronSyncConfig(
        rclone_remote="gdrive:NURTURE/2027 Deployment/Flight Planning",
        work_dir=str(tmp_path / "work"),
        backoff_attempts=3,
        backoff_base_sec=0.01,
    )
    items = cron_sync.list_remote_xlsx(cfg)
    assert len(items) == 1
    assert calls["n"] == 3
    assert sleeps == [0.01, 0.02]


def test_cron_sync_emails_creator_and_last_modifier(tmp_path: Path, monkeypatch):
    import openpyxl

    xlsx_sample, _ = create_sample_flight_plans(tmp_path / "src")
    wb = openpyxl.load_workbook(xlsx_sample)
    wb.properties.creator = "Alice Creator"
    wb.properties.lastModifiedBy = "Bob Modifier"
    wb.save(xlsx_sample)
    wb.close()

    # Create mock rclone.conf with a future-expiry Drive token (dummy test value)
    rclone_conf = tmp_path / "rclone.conf"
    token_json = json.dumps({"access_token": "dummy-test-token", "expiry": "2099-01-01T00:00:00Z"})
    rclone_conf.write_text(f"[gdrive]\ntype = drive\ntoken = {token_json}\n", encoding="utf-8")

    # Mock Drive v3 responses: Shared Drive omits `owners`, so revisions.list provides creator
    get_calls = []

    def fake_requests_get(url, params=None, headers=None, timeout=15):
        get_calls.append((url, params))
        if url.endswith("/files/drv123"):
            assert params.get("supportsAllDrives") == "true"
            return SimpleNamespace(
                ok=True,
                raise_for_status=lambda: None,
                json=lambda: {
                    "owners": [],
                    "lastModifyingUser": {"displayName": "Carol DriveMod", "emailAddress": "carol@example.org"},
                },
            )
        if url.endswith("/files/drv123/revisions"):
            assert "supportsAllDrives" not in (params or {})
            return SimpleNamespace(
                ok=True,
                raise_for_status=lambda: None,
                json=lambda: {
                    "revisions": [
                        {"lastModifyingUser": {"displayName": "Dave DriveCreator", "emailAddress": "dave@example.org"}},
                        {"lastModifyingUser": {"displayName": "Carol DriveMod", "emailAddress": "carol@example.org"}},
                    ]
                },
            )
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(cron_sync.requests, "get", fake_requests_get)

    remote_items = [
        {"Path": "20261023_Friday_TPV/day+2/plan.xlsx", "Size": 1234, "ModTime": "2026-10-21T10:00:00Z", "ID": "drv123"},
    ]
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
            return SimpleNamespace(stdout="", returncode=0)
        raise AssertionError(f"Unexpected command: {cmd}")

    monkeypatch.setattr(cron_sync.subprocess, "run", fake_run)

    cfg = cron_sync.CronSyncConfig(
        rclone_remote="gdrive:NURTURE/2027 Deployment/Flight Planning",
        rclone_config_path=str(rclone_conf),
        work_dir=str(tmp_path / "work"),
        email_enabled=True,
        email_backend="mutt",
        email_to=[],
        email_file_authors=True,
        user_email_map={"Alice Creator": "alice@example.org", "Bob": "bob@example.org"},
    )
    res = cron_sync.run_cron_sync(cfg)
    assert len(res) == 1
    assert len(get_calls) == 2
    assert len(mutt_calls) == 1
    mutt_cmd, mutt_body = mutt_calls[0]
    sep_idx = mutt_cmd.index("--")
    recipients = mutt_cmd[sep_idx + 1 :]
    assert set(recipients) == {"dave@example.org", "alice@example.org", "carol@example.org", "bob@example.org"}
    assert "File Creator:" in mutt_body
    assert "Last Modified By:" in mutt_body

