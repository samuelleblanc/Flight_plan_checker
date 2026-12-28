"""JSON report serializer for flight plan CheckReports."""

from __future__ import annotations

import json
from pathlib import Path

from ..models import CheckReport


def format_json(report: CheckReport, indent: int = 2) -> str:
    return json.dumps(report.to_dict(), indent=indent)


def write_json_report(report: CheckReport, output_path: str | Path) -> Path:
    p = Path(output_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(format_json(report), encoding="utf-8")
    return p
