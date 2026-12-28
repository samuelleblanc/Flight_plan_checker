"""Annotated Excel (.xlsx) exporter preserving moving_lines format plus Audit tabs."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Dict, List

import openpyxl
from openpyxl.styles import Font, PatternFill

from ..models import CheckReport, Finding, Severity


_FILL_ERROR = PatternFill(start_color="FECACA", end_color="FECACA", fill_type="solid")
_FILL_WARN = PatternFill(start_color="FEF08A", end_color="FEF08A", fill_type="solid")
_FILL_OK = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")
_FILL_HDR = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
_FONT_HDR = Font(color="FFFFFF", bold=True)


def _group_findings_by_wp(report: CheckReport) -> Dict[int, List[Finding]]:
    by_wp: Dict[int, List[Finding]] = defaultdict(list)
    for f in report.findings:
        if f.severity == Severity.INFO:
            continue
        if f.wp_index is not None:
            by_wp[f.wp_index].append(f)
        elif f.leg_index is not None:
            by_wp[f.leg_index].append(f)
    return by_wp


def _write_audit_tabs(wb: openpyxl.Workbook, report: CheckReport) -> None:
    # Remove old audit tabs if overwriting
    for name in ("Audit_Summary", "FIR_Crossings"):
        if name in wb.sheetnames:
            del wb[name]

    ws = wb.create_sheet("Audit_Summary")
    headers = ["Severity", "Check", "Code", "Leg", "WP", "Lat", "Lon", "Message", "Recommendation"]
    ws.append(headers)
    for c_idx in range(1, len(headers) + 1):
        cell = ws.cell(1, c_idx)
        cell.fill = _FILL_HDR
        cell.font = _FONT_HDR

    order = {Severity.ERROR: 0, Severity.WARNING: 1, Severity.INFO: 2}
    for f in sorted(report.findings, key=lambda x: (order[x.severity], x.check_id)):
        ws.append([
            f.severity.value,
            f.check_id,
            f.code,
            (f.leg_index + 1) if f.leg_index is not None else "",
            (f.wp_index + 1) if f.wp_index is not None else "",
            round(f.lat, 5) if f.lat is not None else "",
            round(f.lon, 5) if f.lon is not None else "",
            f.message,
            f.recommendation,
        ])
        r = ws.max_row
        fill = _FILL_ERROR if f.severity == Severity.ERROR else (_FILL_WARN if f.severity == Severity.WARNING else None)
        if fill:
            ws.cell(r, 1).fill = fill

    for col_letter, width in [("A", 11), ("B", 12), ("C", 26), ("D", 6), ("E", 6), ("F", 11), ("G", 12), ("H", 62), ("I", 48)]:
        ws.column_dimensions[col_letter].width = width
    ws.freeze_panes = "A2"

    # FIR Crossings tab
    wf = wb.create_sheet("FIR_Crossings")
    f_hdrs = [
        "Leg", "From FIR", "To FIR", "Boundary Lat", "Boundary Lon",
        "Nearest WP", "Dist [NM]", "Named WP?", "FAACIFP18?",
        "Suggested WP", "Suggested Lat", "Suggested Lon", "Suggested Dist [NM]",
    ]
    wf.append(f_hdrs)
    for c_idx in range(1, len(f_hdrs) + 1):
        cell = wf.cell(1, c_idx)
        cell.fill = _FILL_HDR
        cell.font = _FONT_HDR

    for c in report.fir_crossings:
        pub = "Yes" if c.is_published_fix is True else ("No" if c.is_published_fix is False else "N/A")
        sug_wp = c.suggested_fix[0] if c.suggested_fix else ""
        sug_lat = round(c.suggested_fix[1], 5) if c.suggested_fix else round(c.lat, 5)
        sug_lon = round(c.suggested_fix[2], 5) if c.suggested_fix else round(c.lon, 5)
        sug_dist = round(c.suggested_fix[3], 2) if c.suggested_fix else ""
        wf.append([
            c.leg_index + 1,
            c.from_fir or "OUTSIDE",
            c.to_fir or "OUTSIDE",
            round(c.lat, 5),
            round(c.lon, 5),
            c.nearest_wp_name,
            c.nearest_wp_dist_nm,
            "YES" if c.has_named_waypoint else "NO",
            pub,
            sug_wp,
            sug_lat,
            sug_lon,
            sug_dist,
        ])
        wf.cell(wf.max_row, 8).fill = _FILL_OK if c.has_named_waypoint else _FILL_WARN
    wf.freeze_panes = "A2"


def export_annotated_excel(report: CheckReport, output_path: str | Path) -> Path:
    """Export an annotated Excel workbook with flagged waypoints and Audit_Summary/FIR_Crossings tabs."""
    fp = report.flight_plan
    p = Path(output_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    by_wp = _group_findings_by_wp(report)

    src = Path(fp.source_path)
    if fp.source_format == "excel" and src.is_file() and src.suffix.lower() in {".xlsx", ".xlsm"}:
        wb = openpyxl.load_workbook(src)
        target_name = fp.sheet_name if fp.sheet_name in wb.sheetnames else wb.sheetnames[0]
        ws = wb[target_name]
        # Append Check_Status and Check_Flags columns after existing headers
        col_status = (ws.max_column or 27) + 1
        col_notes = col_status + 1
        ws.cell(1, col_status, "Check_Status").fill = _FILL_HDR
        ws.cell(1, col_status).font = _FONT_HDR
        ws.cell(1, col_notes, "Check_Flags").fill = _FILL_HDR
        ws.cell(1, col_notes).font = _FONT_HDR

        for wp in fp.waypoints:
            row = wp.index + 2
            wp_findings = by_wp.get(wp.index, [])
            if any(f.severity == Severity.ERROR for f in wp_findings):
                ws.cell(row, col_status, "ERROR").fill = _FILL_ERROR
            elif wp_findings:
                ws.cell(row, col_status, "WARNING").fill = _FILL_WARN
            else:
                ws.cell(row, col_status, "OK").fill = _FILL_OK
            if wp_findings:
                ws.cell(row, col_notes, " | ".join(f"[{f.code}] {f.message}" for f in wp_findings))
    else:
        # Build a moving_lines-compatible sheet from KML/KMZ input
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = (fp.name or "FlightPlan")[:31]
        hdrs = [
            "WP", "Lat\n[+-90]", "Lon\n[+-180]", "Speed\n[m/s]", "delayT\n[min]",
            "Altitude\n[m]", "UTC\n[hh:mm]", "Dist\n[km]", "Dist\n[Nmi]",
            "Speed\n[kt]", "Altitude\n[kft]", "Bearing\n[deg]", "Comments",
            "WP names", "Turn type", "Check_Status", "Check_Flags",
        ]
        ws.append(hdrs)
        for c_idx in range(1, len(hdrs) + 1):
            ws.cell(1, c_idx).fill = _FILL_HDR
            ws.cell(1, c_idx).font = _FONT_HDR

        for wp in fp.waypoints:
            wp_findings = by_wp.get(wp.index, [])
            status = "ERROR" if any(f.severity == Severity.ERROR for f in wp_findings) else ("WARNING" if wp_findings else "OK")
            notes = " | ".join(f"[{f.code}] {f.message}" for f in wp_findings)
            ws.append([
                wp.wp_number or (wp.index + 1),
                wp.lat,
                wp.lon,
                wp.speed_ms,
                wp.delay_min,
                wp.effective_alt_m,
                round(wp.utc_hours, 4) if wp.utc_hours is not None else "",
                wp.dist_km,
                wp.dist_nm,
                wp.effective_speed_kts,
                wp.alt_kft,
                wp.bearing_deg,
                wp.comments,
                wp.name,
                wp.turn_type,
                status,
                notes,
            ])
            r = ws.max_row
            ws.cell(r, 16).fill = _FILL_ERROR if status == "ERROR" else (_FILL_WARN if status == "WARNING" else _FILL_OK)
        ws.freeze_panes = "A2"

    _write_audit_tabs(wb, report)
    wb.save(p)
    wb.close()
    return p
