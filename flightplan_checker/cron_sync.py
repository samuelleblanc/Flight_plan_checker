"""Automated rclone + email cron runner for monitoring a shared Google Drive folder."""

from __future__ import annotations

import configparser
import datetime as dt
import email.utils
import fcntl
import json
import os
import re
import smtplib
import ssl
import subprocess
import time
from dataclasses import dataclass, field
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import openpyxl
import requests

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


_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_RATE_LIMIT_MARKERS = (
    "ratelimitexceeded",
    "userratelimitexceeded",
    "rate_limit",
    "429",
    "quota exceeded",
)


@dataclass
class FileAuthors:
    """Creator and most recent modifier resolved from Drive API and/or Excel properties."""

    creator_name: str = ""
    creator_emails: List[str] = field(default_factory=list)
    modifier_name: str = ""
    modifier_emails: List[str] = field(default_factory=list)
    sources: List[str] = field(default_factory=list)

    def all_emails(self) -> List[str]:
        """Return deduplicated valid emails preserving order (case-insensitive)."""
        out: List[str] = []
        seen: set[str] = set()
        for addr in [*self.creator_emails, *self.modifier_emails]:
            clean = addr.strip()
            if not clean or "@" not in clean:
                continue
            low = clean.lower()
            if low not in seen:
                seen.add(low)
                out.append(clean)
        return out


@dataclass
class CronSyncConfig:
    """Configuration for ``fpcheck cron-sync``."""

    rclone_remote: str  # e.g. "gdrive:NURTURE/2027 Deployment/Flight Planning"
    work_dir: str = "./fpcheck_cron_work"
    state_file: Optional[str] = None
    day_dir_regex: str = r"(?:^|/)\d{8}_[^/]+/day[+-]?\d+$"  # e.g. 20261023_Friday_TPV/day+2
    file_extensions: Tuple[str, ...] = (".xlsx", ".xlsm")
    report_subdir_name: str = "flightplan_check_reports"
    rclone_bin: str = "rclone"
    rclone_config_path: Optional[str] = None
    rclone_extra_args: List[str] = field(default_factory=list)
    # Rate-limit & listing options
    tpslimit: float = 2.0
    tpslimit_burst: int = 2
    checkers: int = 2
    transfers: int = 1
    fast_list: bool = True
    max_depth: int = 3
    drive_pacer_min_sleep: str = "200ms"
    retries: int = 5
    low_level_retries: int = 10
    retries_sleep: str = "5s"
    recent_days: Optional[int] = None
    use_lockfile: bool = True
    backoff_attempts: int = 3
    backoff_base_sec: float = 5.0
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
    email_file_authors: bool = True
    user_email_map: Dict[str, str] = field(default_factory=dict)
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


def _clean_remote_path(remote: str) -> str:
    """Normalize shell-escaped spaces (e.g. ``\\ ``) and trailing slashes in rclone remote paths."""
    cleaned = remote.replace("\\ ", " ").strip()
    if ":" in cleaned:
        prefix, rest = cleaned.split(":", 1)
        rest = rest.rstrip("/")
        return f"{prefix}:{rest}" if rest else f"{prefix}:"
    return cleaned.rstrip("/")


def _rclone_common_args(cfg: CronSyncConfig, *, is_list: bool = False) -> List[str]:
    """Build rate-limit-friendly rclone CLI arguments placed after the subcommand."""
    args: List[str] = []
    if cfg.rclone_config_path:
        args.extend(["--config", cfg.rclone_config_path])
    if cfg.tpslimit and cfg.tpslimit > 0:
        args.extend(["--tpslimit", str(cfg.tpslimit)])
    if cfg.tpslimit_burst and cfg.tpslimit_burst > 0:
        args.extend(["--tpslimit-burst", str(cfg.tpslimit_burst)])
    if cfg.checkers and cfg.checkers > 0:
        args.extend(["--checkers", str(cfg.checkers)])
    if cfg.drive_pacer_min_sleep:
        args.extend(["--drive-pacer-min-sleep", cfg.drive_pacer_min_sleep])
    if cfg.retries and cfg.retries > 0:
        args.extend(["--retries", str(cfg.retries)])
    if cfg.low_level_retries and cfg.low_level_retries > 0:
        args.extend(["--low-level-retries", str(cfg.low_level_retries)])
    if cfg.retries_sleep:
        args.extend(["--retries-sleep", cfg.retries_sleep])

    if is_list:
        if cfg.fast_list:
            args.append("--fast-list")
        if cfg.max_depth and cfg.max_depth > 0:
            args.extend(["--max-depth", str(cfg.max_depth)])
        args.extend(["--exclude", f"{cfg.report_subdir_name}/**"])
        args.extend(["--exclude", "*_checked.xlsx"])
        args.extend(["--exclude", "*_proposed.xlsx"])
        if cfg.recent_days is not None and cfg.recent_days > 0:
            args.extend(["--max-age", f"{cfg.recent_days}d"])
    else:
        if cfg.transfers and cfg.transfers > 0:
            args.extend(["--transfers", str(cfg.transfers)])

    if cfg.rclone_extra_args:
        args.extend(cfg.rclone_extra_args)
    return args


def _is_rate_limit_error(text: str) -> bool:
    low = (text or "").lower()
    return any(marker in low for marker in _RATE_LIMIT_MARKERS)


def _run_rclone(cmd: List[str], cfg: CronSyncConfig, *, capture_output: bool = False) -> Any:
    """Execute an rclone command with exponential backoff on Google Drive rate-limit errors."""
    attempts = max(1, int(cfg.backoff_attempts))
    for attempt in range(attempts):
        try:
            if capture_output:
                return subprocess.run(cmd, capture_output=True, text=True, check=True)
            return subprocess.run(cmd, check=True)
        except subprocess.CalledProcessError as exc:
            err_text = f"{getattr(exc, 'stderr', '') or ''}\n{getattr(exc, 'stdout', '') or ''}\n{exc}"
            if _is_rate_limit_error(err_text):
                if attempt + 1 < attempts:
                    sleep_s = cfg.backoff_base_sec * (2 ** attempt)
                    time.sleep(sleep_s)
                    continue
                raise RuntimeError(
                    f"rclone failed due to Google Drive rate limiting after {attempts} attempt(s): {err_text.strip()}\n"
                    "Hint: configure your own Google Cloud OAuth client_id/client_secret in `rclone config` "
                    "(https://rclone.org/drive/#making-your-own-client-id) — rclone's shared client_id is heavily "
                    "rate-limited and being retired. You can also lower `tpslimit` or set `recent_days` in cron_config.json."
                ) from exc
            raise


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
    """Run ``rclone lsjson -R --files-only`` with throttling and return matching flight plan entries."""
    remote = _clean_remote_path(cfg.rclone_remote)
    cmd = [cfg.rclone_bin, "lsjson", "-R", "--files-only", *_rclone_common_args(cfg, is_list=True), remote]
    res = _run_rclone(cmd, cfg, capture_output=True)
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
    remote = _clean_remote_path(cfg.rclone_remote)
    src = f"{remote.rstrip('/')}/{remote_rel.lstrip('/')}"
    cmd = [cfg.rclone_bin, "copyto", *_rclone_common_args(cfg, is_list=False), src, str(local_dst)]
    _run_rclone(cmd, cfg, capture_output=False)


def _rclone_upload_dir(cfg: CronSyncConfig, local_dir: Path, remote_dir_rel: str) -> str:
    remote = _clean_remote_path(cfg.rclone_remote)
    remote_dst = f"{remote.rstrip('/')}/{remote_dir_rel.strip('/')}/{cfg.report_subdir_name}"
    cmd = [cfg.rclone_bin, "copy", *_rclone_common_args(cfg, is_list=False), str(local_dir), remote_dst]
    _run_rclone(cmd, cfg, capture_output=False)
    return remote_dst


def _parse_iso_expiry(expiry_raw: str) -> Optional[dt.datetime]:
    if not expiry_raw:
        return None
    s = expiry_raw.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    # Truncate nanoseconds to microseconds for Python fromisoformat compatibility
    s = re.sub(r"(\.\d{6})\d+", r"\1", s)
    try:
        parsed = dt.datetime.fromisoformat(s)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed
    except ValueError:
        return None


def _load_rclone_drive_section(cfg: CronSyncConfig) -> Optional[str]:
    """Read and refresh (if needed) the Drive OAuth access token from rclone.conf without spawning a subprocess."""
    remote = _clean_remote_path(cfg.rclone_remote)
    if ":" not in remote:
        return None
    remote_name = remote.split(":", 1)[0].strip()
    if not remote_name:
        return None

    candidates: List[Path] = []
    if cfg.rclone_config_path:
        candidates.append(Path(cfg.rclone_config_path).expanduser())
    env_cfg = os.environ.get("RCLONE_CONFIG")
    if env_cfg:
        candidates.append(Path(env_cfg).expanduser())
    candidates.append(Path.home() / ".config" / "rclone" / "rclone.conf")

    conf_path = next((p for p in candidates if p.is_file()), None)
    if conf_path is None:
        return None

    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read(conf_path, encoding="utf-8")
    except Exception:
        return None

    if not parser.has_section(remote_name):
        return None
    section = parser[remote_name]
    if section.get("type", "").strip().lower() != "drive":
        return None

    token_raw = section.get("token", "").strip()
    if not token_raw:
        return None
    try:
        token_data = json.loads(token_raw)
    except Exception:
        return None

    access_token = str(token_data.get("access_token") or "").strip()
    expiry_dt = _parse_iso_expiry(str(token_data.get("expiry") or ""))
    now_utc = dt.datetime.now(dt.timezone.utc)
    needs_refresh = not access_token or (
        expiry_dt is not None and expiry_dt <= now_utc + dt.timedelta(seconds=60)
    )

    if needs_refresh:
        refresh_token = str(token_data.get("refresh_token") or "").strip()
        client_id = section.get("client_id", "").strip()
        client_secret = section.get("client_secret", "").strip()
        if refresh_token and client_id and client_secret:
            try:
                resp = requests.post(
                    "https://oauth2.googleapis.com/token",
                    data={
                        "client_id": client_id,
                        "client_secret": client_secret,
                        "refresh_token": refresh_token,
                        "grant_type": "refresh_token",
                    },
                    timeout=15,
                )
                resp.raise_for_status()
                refreshed = resp.json()
                new_token = str(refreshed.get("access_token") or "").strip()
                if new_token:
                    return new_token
            except Exception:
                return access_token or None

    return access_token or None


def _fetch_drive_file_authors(file_id: str, access_token: str) -> Tuple[str, str, str, str]:
    """Query Google Drive API v3 for (creator_name, creator_email, mod_name, mod_email)."""
    headers = {"Authorization": f"Bearer {access_token}"}
    creator_name = ""
    creator_email = ""
    mod_name = ""
    mod_email = ""

    meta_resp = requests.get(
        f"https://www.googleapis.com/drive/v3/files/{file_id}",
        params={
            "supportsAllDrives": "true",
            "fields": "owners(displayName,emailAddress),lastModifyingUser(displayName,emailAddress),sharingUser(displayName,emailAddress)",
        },
        headers=headers,
        timeout=15,
    )
    meta_resp.raise_for_status()
    meta = meta_resp.json() or {}

    owners = meta.get("owners") or []
    if owners and isinstance(owners[0], dict):
        creator_name = str(owners[0].get("displayName") or "").strip()
        creator_email = str(owners[0].get("emailAddress") or "").strip()

    lmu = meta.get("lastModifyingUser") or {}
    if isinstance(lmu, dict):
        mod_name = str(lmu.get("displayName") or "").strip()
        mod_email = str(lmu.get("emailAddress") or "").strip()

    # Shared Drives typically omit `owners`; fall back to revisions.list (without supportsAllDrives).
    if not creator_email or not mod_email:
        rev_resp = requests.get(
            f"https://www.googleapis.com/drive/v3/files/{file_id}/revisions",
            params={
                "pageSize": "200",
                "fields": "revisions(lastModifyingUser(displayName,emailAddress),modifiedTime)",
            },
            headers=headers,
            timeout=15,
        )
        if rev_resp.ok:
            revs = (rev_resp.json() or {}).get("revisions") or []
            if revs:
                first_user = (revs[0] or {}).get("lastModifyingUser") or {}
                last_user = (revs[-1] or {}).get("lastModifyingUser") or {}
                if not creator_name:
                    creator_name = str(first_user.get("displayName") or "").strip()
                if not creator_email:
                    creator_email = str(first_user.get("emailAddress") or "").strip()
                if not mod_name:
                    mod_name = str(last_user.get("displayName") or "").strip()
                if not mod_email:
                    mod_email = str(last_user.get("emailAddress") or "").strip()

    return creator_name, creator_email, mod_name, mod_email


def _extract_xlsx_authors(xlsx_path: Path) -> Tuple[str, str]:
    """Extract (creator, lastModifiedBy) from Excel workbook properties."""
    if not xlsx_path.is_file() or xlsx_path.suffix.lower() not in {".xlsx", ".xlsm"}:
        return "", ""
    wb = None
    try:
        wb = openpyxl.load_workbook(xlsx_path, read_only=True)
        props = wb.properties
        creator = str(props.creator or "").strip()
        modifier = str(props.lastModifiedBy or "").strip()
        return creator, modifier
    except Exception:
        return "", ""
    finally:
        if wb is not None:
            try:
                wb.close()
            except Exception:
                pass


def _lookup_emails_for_identity(identity: str, user_email_map: Dict[str, str]) -> List[str]:
    """Resolve inline email addresses and map display names using user_email_map."""
    if not identity or not identity.strip():
        return []
    found: List[str] = []
    seen: set[str] = set()

    def _add(addr: str) -> None:
        clean = addr.strip()
        if clean and "@" in clean and clean.lower() not in seen:
            seen.add(clean.lower())
            found.append(clean)

    for m in _EMAIL_RE.findall(identity):
        _add(m)

    if user_email_map:
        id_low = identity.strip().lower()
        exact_matched = False
        for key, email_val in user_email_map.items():
            if key.strip().lower() == id_low:
                _add(email_val)
                exact_matched = True
        if not exact_matched:
            for key, email_val in user_email_map.items():
                k_low = key.strip().lower()
                if len(k_low) >= 3 and (k_low in id_low or id_low in k_low):
                    _add(email_val)
    return found


def resolve_file_authors(cfg: CronSyncConfig, item: Dict[str, Any], local_xlsx: Path) -> FileAuthors:
    """Resolve creator and most recent modifier names & emails from Drive API and Excel metadata."""
    authors = FileAuthors()
    if not cfg.email_file_authors:
        return authors

    def _add_unique(target: List[str], values: Sequence[str]) -> None:
        seen = {v.lower() for v in target}
        for v in values:
            clean = v.strip()
            if clean and "@" in clean and clean.lower() not in seen:
                seen.add(clean.lower())
                target.append(clean)

    # 1. Google Drive API v3 metadata (via rclone's OAuth token)
    file_id = str(item.get("ID") or "").strip()
    if file_id:
        access_token = _load_rclone_drive_section(cfg)
        if access_token:
            try:
                c_name, c_email, m_name, m_email = _fetch_drive_file_authors(file_id, access_token)
                if c_name:
                    authors.creator_name = c_name
                if c_email:
                    _add_unique(authors.creator_emails, [c_email])
                if m_name:
                    authors.modifier_name = m_name
                if m_email:
                    _add_unique(authors.modifier_emails, [m_email])
                if c_name or c_email or m_name or m_email:
                    authors.sources.append("drive_api")
            except Exception:
                pass

    # 2. Excel workbook properties (fallback / supplement)
    xl_creator, xl_modifier = _extract_xlsx_authors(local_xlsx)
    if xl_creator:
        if not authors.creator_name:
            authors.creator_name = xl_creator
        _add_unique(authors.creator_emails, _lookup_emails_for_identity(xl_creator, cfg.user_email_map))
        if "xlsx_props" not in authors.sources:
            authors.sources.append("xlsx_props")
    if xl_modifier:
        if not authors.modifier_name:
            authors.modifier_name = xl_modifier
        _add_unique(authors.modifier_emails, _lookup_emails_for_identity(xl_modifier, cfg.user_email_map))
        if "xlsx_props" not in authors.sources:
            authors.sources.append("xlsx_props")

    # Also allow user_email_map lookup on Drive display names if email was absent
    if authors.creator_name and not authors.creator_emails:
        _add_unique(authors.creator_emails, _lookup_emails_for_identity(authors.creator_name, cfg.user_email_map))
    if authors.modifier_name and not authors.modifier_emails:
        _add_unique(authors.modifier_emails, _lookup_emails_for_identity(authors.modifier_name, cfg.user_email_map))

    return authors


def _merge_recipients(base: Sequence[str], extra: Sequence[str]) -> List[str]:
    out: List[str] = []
    seen: set[str] = set()
    for addr in [*base, *extra]:
        clean = addr.strip()
        if not clean or "@" not in clean:
            continue
        low = clean.lower()
        if low not in seen:
            seen.add(low)
            out.append(clean)
    return out


def send_report_email(
    cfg: CronSyncConfig,
    remote_rel: str,
    reports: List[CheckReport],
    output_files: Sequence[Path],
    remote_report_dir: Optional[str] = None,
    authors: Optional[FileAuthors] = None,
) -> List[str]:
    """Send an email summarizing check results with generated reports attached (via mutt or SMTP).

    Returns the deduplicated list of recipients emailed.
    """
    if not cfg.email_enabled:
        return []

    author_emails = authors.all_emails() if (cfg.email_file_authors and authors is not None) else []
    recipients = _merge_recipients(cfg.email_to, author_emails)
    if not recipients:
        return []

    backend = cfg.email_backend.strip().lower()
    if backend == "smtp" and not cfg.smtp_host:
        return []

    worst = "PASS"
    if any(r.error_count > 0 for r in reports):
        worst = "FAIL"
    elif any(r.warning_count > 0 for r in reports):
        worst = "PASS_WITH_WARNINGS"

    total_err = sum(r.error_count for r in reports)
    total_warn = sum(r.warning_count for r in reports)
    fname = Path(remote_rel).name
    subject = f"[FlightPlan Check: {worst}] {fname} ({total_err} Errors, {total_warn} Warnings)"

    remote_clean = _clean_remote_path(cfg.rclone_remote)
    body_lines = [
        "Automated Flight Plan Check Report",
        f"Remote File : {remote_clean.rstrip('/')}/{remote_rel}",
    ]
    if remote_report_dir:
        body_lines.append(f"Uploaded To : {remote_report_dir}")
    if authors and (authors.creator_name or authors.creator_emails):
        c_str = authors.creator_name
        if authors.creator_emails:
            c_emails = ", ".join(authors.creator_emails)
            c_str = f"{c_str} <{c_emails}>" if c_str else c_emails
        body_lines.append(f"File Creator: {c_str}")
    if authors and (authors.modifier_name or authors.modifier_emails):
        m_str = authors.modifier_name
        if authors.modifier_emails:
            m_emails = ", ".join(authors.modifier_emails)
            m_str = f"{m_str} <{m_emails}>" if m_str else m_emails
        body_lines.append(f"Last Modified By: {m_str}")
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
        cmd.extend(recipients)
        env = os.environ.copy()
        if cfg.email_from:
            env["EMAIL"] = cfg.email_from
        subprocess.run(cmd, input=body_text, text=True, env=env, check=True)
        return recipients

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = cfg.email_from or cfg.smtp_user
    msg["To"] = ", ".join(recipients)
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
    return recipients


def run_cron_sync(cfg: CronSyncConfig) -> List[Dict[str, Any]]:
    """Scan remote Drive folder, check new/updated xlsx files, upload reports, and send emails."""
    work_root = Path(cfg.work_dir).expanduser().resolve()
    work_root.mkdir(parents=True, exist_ok=True)
    lock_handle = None
    if cfg.use_lockfile:
        lock_path = work_root / ".cron_sync.lock"
        lock_handle = lock_path.open("w", encoding="utf-8")
        try:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(f"Another fpcheck cron-sync run holds lock {lock_path}; skipping.")
            lock_handle.close()
            return []

    try:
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
            authors = resolve_file_authors(cfg, item, local_in)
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
            recipients = send_report_email(
                cfg,
                rel_path,
                reports,
                out_files,
                remote_report_dir=remote_report_dir,
                authors=authors,
            )

            creator_label = authors.creator_name or (", ".join(authors.creator_emails) if authors.creator_emails else "")
            modifier_label = authors.modifier_name or (", ".join(authors.modifier_emails) if authors.modifier_emails else "")
            state[rel_path] = {
                "ModTime": item.get("ModTime"),
                "Size": item.get("Size"),
                "ID": item.get("ID", ""),
                "checked_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "remote_report_dir": remote_report_dir,
                "errors": sum(r.error_count for r in reports),
                "warnings": sum(r.warning_count for r in reports),
                "recipients": recipients,
                "creator": creator_label,
                "last_modified_by": modifier_label,
            }
            _save_state(state_path, state)
            results.append({
                "path": rel_path,
                "status": "PROCESSED",
                "remote_report_dir": remote_report_dir,
                "errors": state[rel_path]["errors"],
                "warnings": state[rel_path]["warnings"],
                "recipients": recipients,
                "creator": creator_label,
                "last_modified_by": modifier_label,
            })

        return results
    finally:
        if lock_handle is not None:
            try:
                fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass
            lock_handle.close()
