"""Automated rclone + email cron runner for monitoring a shared Google Drive folder."""

from __future__ import annotations

import datetime as dt
import email.utils
import json
import os
import re
import smtplib
import ssl
import subprocess
from dataclasses import asdict, dataclass, field
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .checks import run_checks
from .loaders import load_flight_plans
from .models import CheckConfig, CheckReport
from .movinglines_bridge import MovingLinesBridge
from .proposer import export_proposed_excel, propose_flight_plan
from .reporters import (
    export_annotated_excel,
    export_annotated_kml,
    format_terminal_summary,
    write_html_map_report,
    write_json_report,
    write_markdown_report,
)


@dataclass
class CronSyncConfig:
    """Configuration for ``fpcheck cron-sync``."""

    rclone_remote: str  # e.g. "gdrive:NURTURE_2027/Flight_Plans"
    work_dir: str = "./fpcheck_cron_work"
    state_file: Optional[str] = None
    day_dir_regex: str = r"^\d{8}_[^/]+/day[+-]?\d+$"  # e.g. 20261023_Friday_TPV/day+2
    file_extensions: Tuple[str, ...] = (".xlsx", ".xlsm")
    report_subdir_name: str = "flightplan_check_reports"
    rclone_bin: str = "rclone"
    rclone_extra_args: List[str] = field(default_factory=list)
    movinglines_dir: Optional[str] = None
    propose: bool = True
    dry_run: bool = False
    force: bool = False
    # Check options
    check_config: CheckConfig = field(default_factory=CheckConfig)
    # Email options
    email_enabled: bool = True
    email_backend: str = "mutt"  # "mutt" or "smtp"
    mutt_bin: str = "mutt"
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_use_tls: bool = True
    smtp_use_ssl: bool = False
    smtp_user: str = ""
    smtp_password_env: str = "FPCHECK_SMTP_PASSWORD"
    email_from: str = ""
    email_to: List[str] = field(default_factory=list)
    attach_max_mb: float = 18.0

    @classmethod
    def from_json_file(cls, path: str | Path) -> "CronSyncConfig":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        chk_raw = raw.pop("check_config", {}) or {}
        chk = CheckConfig(**chk_raw)
        if "file_extensions" in raw and isinstance(raw["file_extensions"], list):
            raw["file_extensions"] = tuple(raw["file_extensions"])
        return cls(check_config=chk, **raw)


def _should_ignore_remote_file(rel_path: str, cfg: CronSyncConfig) -> bool:
    """Skip generated outputs, lockfiles, and files inside report subdirectories."""
    norm = rel_path.replace("\\", "/").strip("/")
    parts = norm.split("/")
    if any(p == cfg.report_subdir_name for p in parts[:-1]):
        return True
    name = parts[-1]
    lower = name.lower()
    if name.startswith("~$") or name.startswith("."):
        return True
    if lower.endswith("_checked.xlsx") or lower.endswith("_proposed.xlsx"):
        return True
    if not any(lower.endswith(ext.lower()) for ext in cfg.file_extensions):
        return True
    return False


def matches_target_dir(rel_path: str, day_dir_regex: str) -> bool:
    """Return True if the file's parent directory matches ``day_dir_regex``."""
    norm = rel_path.replace("\\", "/").strip("/")
    if "/" not in norm:
        return False
    parent = norm.rsplit("/", 1)[0]
    return bool(re.search(day_dir_regex, parent, flags=re.IGNORECASE))


def list_remote_xlsx(cfg: CronSyncConfig) -> List[Dict[str, Any]]:
    """Run ``rclone lsjson -R --files-only`` and return matching flight plan entries."""
    cmd = [cfg.rclone_bin, "lsjson", "-R", "--files-only", *cfg.rclone_extra_args, cfg.rclone_remote]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    items = json.loads(res.stdout or "[]")
    matched: List[Dict[str, Any]] = []
    for item in items:
        rel_path = str(item.get("Path") or "")
        if not rel_path or _should_ignore_remote_file(rel_path, cfg):
            continue
        if cfg.day_dir_regex and not matches_target_dir(rel_path, cfg.day_dir_regex):
            continue
        matched.append(item)
    return matched


def _load_state(state_path: Path) -> Dict[str, Dict[str, Any]]:
    if not state_path.is_file():
        return {}
    try:
        return json.loads(state_path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_state(state_path: Path, state: Dict[str, Dict[str, Any]]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")


def _file_needs_processing(item: Dict[str, Any], state: Dict[str, Dict[str, Any]], force: bool) -> bool:
    if force:
        return True
    rel = str(item.get("Path") or "")
    prev = state.get(rel)
    if not prev:
        return True
    return prev.get("ModTime") != item.get("ModTime") or prev.get("Size") != item.get("Size")


def _rclone_copyto(cfg: CronSyncConfig, remote_rel: str, local_dst: Path) -> None:
    local_dst.parent.mkdir(parents=True, exist_ok=True)
    src = f"{cfg.rclone_remote.rstrip('/')}/{remote_rel.lstrip('/')}"
    cmd = [cfg.rclone_bin, "copyto", *cfg.rclone_extra_args, src, str(local_dst)]
    subprocess.run(cmd, check=True)


def _rclone_upload_dir(cfg: CronSyncConfig, local_dir: Path, remote_dir_rel: str) -> str:
    remote_dst = f"{cfg.rclone_remote.rstrip('/')}/{remote_dir_rel.strip('/')}/{cfg.report_subdir_name}"
    cmd = [cfg.rclone_bin, "copy", *cfg.rclone_extra_args, str(local_dir), remote_dst]
    subprocess.run(cmd, check=True)
    return remote_dst


def send_report_email(
    cfg: CronSyncConfig,
    remote_rel: str,
    reports: List[CheckReport],
    output_files: Sequence[Path],
    remote_report_dir: Optional[str] = None,
) -> None:
    """Send an email summarizing check results with generated reports attached (via mutt or SMTP)."""
    if not cfg.email_enabled or not cfg.email_to:
        return

    backend = cfg.email_backend.strip().lower()
    if backend == "smtp" and not cfg.smtp_host:
        return

    worst = "PASS"
    if any(r.error_count > 0 for r in reports):
        worst = "FAIL"
    elif any(r.warning_count > 0 for r in reports):
        worst = "PASS_WITH_WARNINGS"

    total_err = sum(r.error_count for r in reports)
    total_warn = sum(r.warning_count for r in reports)
    fname = Path(remote_rel).name
    subject = f"[FlightPlan Check: {worst}] {fname} ({total_err} Errors, {total_warn} Warnings)"

    body_lines = [
        "Automated Flight Plan Check Report",
        f"Remote File : {cfg.rclone_remote.rstrip('/')}/{remote_rel}",
    ]
    if remote_report_dir:
        body_lines.append(f"Uploaded To : {remote_report_dir}")
    body_lines.append("")
    for r in reports:
        body_lines.append(format_terminal_summary(r, verbose=True))
        body_lines.append("")
    body_text = "\n".join(body_lines)

    # Select attachments up to attach_max_mb (prioritize md, xlsx, html, kml, json)
    max_bytes = int(cfg.attach_max_mb * 1024 * 1024)
    attached_bytes = 0
    priority = {".md": 0, ".xlsx": 1, ".html": 2, ".kml": 3, ".kmz": 3, ".json": 4}
    attachments: List[Path] = []
    for fpath in sorted(output_files, key=lambda p: (priority.get(p.suffix.lower(), 9), p.name)):
        if not fpath.is_file():
            continue
        sz = fpath.stat().st_size
        if attached_bytes + sz > max_bytes:
            continue
        attachments.append(fpath)
        attached_bytes += sz

    if backend == "mutt":
        cmd = [cfg.mutt_bin, "-s", subject]
        if attachments:
            cmd.append("-a")
            cmd.extend(str(p) for p in attachments)
        cmd.append("--")
        cmd.extend(cfg.email_to)
        env = os.environ.copy()
        if cfg.email_from:
            env["EMAIL"] = cfg.email_from
        subprocess.run(cmd, input=body_text, text=True, env=env, check=True)
        return

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = cfg.email_from or cfg.smtp_user
    msg["To"] = ", ".join(cfg.email_to)
    msg["Date"] = email.utils.formatdate(localtime=True)
    msg.set_content(body_text)

    for fpath in attachments:
        data = fpath.read_bytes()
        maintype = "text" if fpath.suffix.lower() in {".md", ".html", ".json"} else "application"
        subtype = fpath.suffix.lstrip(".").lower() or "octet-stream"
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=fpath.name)

    password = os.environ.get(cfg.smtp_password_env, "")
    ctx = ssl.create_default_context()
    if cfg.smtp_use_ssl:
        with smtplib.SMTP_SSL(cfg.smtp_host, cfg.smtp_port, context=ctx, timeout=30) as srv:
            if cfg.smtp_user and password:
                srv.login(cfg.smtp_user, password)
            srv.send_message(msg)
    else:
        with smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=30) as srv:
            if cfg.smtp_use_tls:
                srv.starttls(context=ctx)
            if cfg.smtp_user and password:
                srv.login(cfg.smtp_user, password)
            srv.send_message(msg)


def run_cron_sync(cfg: CronSyncConfig) -> List[Dict[str, Any]]:
    """Scan remote Drive folder, check new/updated xlsx files, upload reports, and send emails."""
    work_root = Path(cfg.work_dir).expanduser().resolve()
    work_root.mkdir(parents=True, exist_ok=True)
    state_path = Path(cfg.state_file).expanduser().resolve() if cfg.state_file else (work_root / "cron_state.json")
    state = _load_state(state_path)

    items = list_remote_xlsx(cfg)
    pending = [it for it in items if _file_needs_processing(it, state, cfg.force)]
    results: List[Dict[str, Any]] = []

    if not pending:
        return results

    chk_cfg = cfg.check_config
    if cfg.movinglines_dir and not chk_cfg.movinglines_dir:
        chk_cfg.movinglines_dir = cfg.movinglines_dir
    bridge = MovingLinesBridge(movinglines_dir=chk_cfg.movinglines_dir)

    for item in pending:
        rel_path = str(item["Path"]).replace("\\", "/").strip("/")
        parent_rel = rel_path.rsplit("/", 1)[0] if "/" in rel_path else ""
        stem = Path(rel_path).stem

        if cfg.dry_run:
            results.append({"path": rel_path, "status": "DRY_RUN"})
            continue

        job_dir = work_root / "jobs" / stem
        local_in = job_dir / "input" / Path(rel_path).name
        out_dir = job_dir / "reports"
        out_dir.mkdir(parents=True, exist_ok=True)

        _rclone_copyto(cfg, rel_path, local_in)
        plans = load_flight_plans(local_in, bridge=bridge)

        reports: List[CheckReport] = []
        out_files: List[Path] = []
        for plan in plans:
            rep = run_checks(plan, config=chk_cfg, bridge=bridge)
            reports.append(rep)
            p_stem = stem if len(plans) == 1 else f"{stem}_{plan.name.replace(' ', '_')}"
            out_files.extend([
                write_markdown_report(rep, out_dir / f"{p_stem}_report.md"),
                write_json_report(rep, out_dir / f"{p_stem}_report.json"),
                write_html_map_report(rep, out_dir / f"{p_stem}_map.html"),
                export_annotated_excel(rep, out_dir / f"{p_stem}_checked.xlsx"),
                export_annotated_kml(rep, out_dir / f"{p_stem}_checked.kml"),
            ])
            if cfg.propose:
                proposed, changes = propose_flight_plan(plan, rep, config=chk_cfg, bridge=bridge)
                out_files.append(export_proposed_excel(proposed, changes, out_dir / f"{p_stem}_proposed.xlsx"))

        remote_report_dir = _rclone_upload_dir(cfg, out_dir, parent_rel)
        send_report_email(cfg, rel_path, reports, out_files, remote_report_dir=remote_report_dir)

        state[rel_path] = {
            "ModTime": item.get("ModTime"),
            "Size": item.get("Size"),
            "ID": item.get("ID", ""),
            "checked_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "remote_report_dir": remote_report_dir,
            "errors": sum(r.error_count for r in reports),
            "warnings": sum(r.warning_count for r in reports),
        }
        _save_state(state_path, state)
        results.append({
            "path": rel_path,
            "status": "PROCESSED",
            "remote_report_dir": remote_report_dir,
            "errors": state[rel_path]["errors"],
            "warnings": state[rel_path]["warnings"],
        })

    return results
