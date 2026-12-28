"""Excel flight plan loader supporting moving_lines workbooks and generic spreadsheets."""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import openpyxl

from ..models import FlightPlan, SpecialPoint, Waypoint
from ..movinglines_bridge import MovingLinesBridge


# Columns to ignore when treating a workbook sheet as a flight plan.
_IGNORED_SHEETS = {"special_points", "audit_summary", "fir_crossings", "proposed_changes", "notes", "readme", "summary"}


def _norm_header(val: Any) -> str:
    if val is None:
        return ""
    s = str(val).replace("\n", " ").replace("\r", " ").strip().lower()
    s = re.sub(r"\s+", " ", s)
    return s


def _to_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return None if (f != f) else f  # NaN check
    s = str(val).strip()
    if not s or s.lower() in {"nan", "none", "n/a", "-", "null"}:
        return None
    # Strip trailing unit labels if present
    m = re.match(r"^([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)", s)
    if m:
        return float(m.group(1))
    return None


def _parse_lat_lon_cell(val: Any, is_lat: bool) -> Optional[float]:
    """Parse decimal degrees or DMS/DM string like '37 37.13N' or 'N37 37 08'."""
    f = _to_float(val)
    if f is not None and isinstance(val, (int, float)):
        return f
    if val is None:
        return None
    s = str(val).strip().upper()
    if not s:
        return None
    # Plain decimal string with optional hemisphere
    m_dec = re.match(r"^([NSEW])?\s*([+-]?\d+(?:\.\d+)?)\s*([NSEW])?$", s)
    if m_dec:
        hem = m_dec.group(1) or m_dec.group(3)
        deg = float(m_dec.group(2))
        if hem in {"S", "W"}:
            deg = -abs(deg)
        elif hem in {"N", "E"}:
            deg = abs(deg)
        return deg

    # Degrees + decimal minutes or DMS
    m_dms = re.match(
        r"^([NSEW])?\s*([+-]?\d+)\s*[°:\s]\s*(\d+(?:\.\d+)?)(?:\s*[':\s]\s*(\d+(?:\.\d+)?)\s*\"?)?\s*([NSEW])?$",
        s,
    )
    if m_dms:
        hem = m_dms.group(1) or m_dms.group(5)
        d = float(m_dms.group(2))
        mn = float(m_dms.group(3))
        sec = float(m_dms.group(4)) if m_dms.group(4) else 0.0
        sign = -1.0 if d < 0 else 1.0
        deg = sign * (abs(d) + mn / 60.0 + sec / 3600.0)
        if hem in {"S", "W"}:
            deg = -abs(deg)
        elif hem in {"N", "E"}:
            deg = abs(deg)
        return deg
    return f


def _parse_time_hours(val: Any) -> Optional[float]:
    """Parse UTC/Local time cell into decimal hours."""
    if val is None:
        return None
    if isinstance(val, dt.timedelta):
        return val.total_seconds() / 3600.0
    if isinstance(val, dt.datetime):
        return val.hour + val.minute / 60.0 + val.second / 3600.0
    if isinstance(val, dt.time):
        return val.hour + val.minute / 60.0 + val.second / 3600.0
    if isinstance(val, (int, float)):
        f = float(val)
        if f != f:
            return None
        # Excel stores hh:mm as fraction of a 24-hour day (0..~1.5).
        # moving_lines writes hours/24.0 into Excel cells formatted as hh:mm.
        if 0.0 <= f <= 2.0:
            return f * 24.0
        return f
    s = str(val).strip()
    if not s or s.lower() in {"nan", "none", "n/a", "-"}:
        return None
    m = re.match(r"^(\d{1,3}):(\d{2})(?::(\d{2}(?:\.\d+)?))?$", s)
    if m:
        hh = int(m.group(1))
        mm = int(m.group(2))
        ss = float(m.group(3)) if m.group(3) else 0.0
        return hh + mm / 60.0 + ss / 3600.0
    return _to_float(s)


def _map_columns(headers: List[str]) -> Dict[str, int]:
    """Map semantic flight plan fields to 0-based Excel column indices."""
    col: Dict[str, int] = {}
    for idx, h in enumerate(headers):
        if not h:
            continue
        # moving_lines exact/canonical header patterns
        if h in {"wp", "wp#", "wp #", "waypoint #", "num"} and "wp_number" not in col:
            col["wp_number"] = idx
        elif ("lat" in h) and ("local" not in h) and ("lat" not in col):
            col["lat"] = idx
        elif ("lon" in h) and ("lon" not in col):
            col["lon"] = idx
        elif ("speed" in h or "tas" in h) and ("[m/s]" in h or "m/s" in h):
            col["speed_ms"] = idx
        elif ("speed" in h or "tas" in h or h == "gs") and ("[kt" in h or "kt" in h or "kts" in h or "knot" in h):
            col["speed_kts"] = idx
        elif h in {"speed", "tas"} and "speed_kts" not in col and "speed_ms" not in col:
            col["speed_kts"] = idx
        elif "delay" in h:
            col["delay_min"] = idx
        elif ("alt" in h) and ("[m]" in h or "(m)" in h):
            col["alt_m"] = idx
        elif ("alt" in h) and ("kft" in h):
            col["alt_kft"] = idx
        elif ("alt" in h) and ("ft" in h):
            col["alt_ft"] = idx
        elif h in {"alt", "altitude"} and "alt_m" not in col and "alt_kft" not in col and "alt_ft" not in col:
            col["alt_ft"] = idx
        elif "cumlegt" in h or "cum legt" in h:
            col["cum_time"] = idx
        elif "utc" in h:
            col["utc"] = idx
        elif "localt" in h or "local t" in h or h == "local":
            col["local"] = idx
        elif h.startswith("legt") or "leg t" in h or "leg time" in h:
            col["leg_time"] = idx
        elif "cumdist" in h and "km" in h:
            col["cum_dist_km"] = idx
        elif "cumdist" in h and ("nmi" in h or "nm" in h):
            col["cum_dist_nm"] = idx
        elif "dist" in h and "km" in h and "cum" not in h:
            col["dist_km"] = idx
        elif "dist" in h and ("nmi" in h or "nm" in h) and "cum" not in h:
            col["dist_nm"] = idx
        elif "bearing" in h or h in {"hdg", "track", "crs"}:
            col["bearing"] = idx
        elif "climbt" in h or "climb t" in h:
            col["climb_time"] = idx
        elif "comment" in h or "note" in h or "remark" in h:
            col["comments"] = idx
        elif h in {"wp names", "wpname", "wp_name", "wp name", "waypoint", "waypoint name", "name", "fix", "ident"}:
            col["name"] = idx
        elif "hdwind" in h and "kt" in h:
            col["headwind_kts"] = idx
        elif "turn type" in h or "turntype" in h:
            col["turn_type"] = idx
        elif "turnt" in h or "turn t" in h:
            col["turn_time"] = idx
    return col


def _extract_sheet_metadata(ws: openpyxl.worksheet.worksheet.Worksheet, header_len: int) -> Tuple[Optional[str], Optional[str], Dict[str, Any]]:
    """Extract moving_lines datestr, campaign, and creator metadata from cells to the right of headers."""
    date_str: Optional[str] = None
    campaign: Optional[str] = None
    meta: Dict[str, Any] = {}
    max_col = min(ws.max_column or 0, max(header_len + 10, 38))
    start_col = max(1, min(header_len + 1, 22))
    for r in range(1, min(ws.max_row or 1, 6) + 1):
        for c in range(start_col, max_col + 1):
            v = ws.cell(r, c).value
            if v is None:
                continue
            if isinstance(v, (dt.date, dt.datetime)) and date_str is None:
                date_str = v.strftime("%Y-%m-%d")
                camp_val = ws.cell(r, c + 1).value
                if camp_val and str(camp_val).strip():
                    campaign = str(camp_val).strip()
            else:
                s = str(v).strip()
                if re.match(r"^\d{4}-\d{2}-\d{2}$", s) and date_str is None:
                    date_str = s
                    camp_val = ws.cell(r, c + 1).value
                    if camp_val and str(camp_val).strip():
                        campaign = str(camp_val).strip()
                elif "moving_lines" in s.lower():
                    meta["created_by"] = "moving_lines"
                    ver = ws.cell(r + 1, c).value
                    if ver is not None:
                        meta["moving_lines_version"] = str(ver).strip()
    return date_str, campaign, meta


def load_excel_flight_plans(
    path: str | Path,
    sheet_name: Optional[str] = None,
    bridge: Optional[MovingLinesBridge] = None,
) -> List[FlightPlan]:
    """Load flight plan sheets from a moving_lines or generic Excel workbook (.xlsx/.xlsm)."""
    p = Path(path).expanduser().resolve()
    wb = openpyxl.load_workbook(p, data_only=True, read_only=False)
    br = bridge or MovingLinesBridge()
    plans: List[FlightPlan] = []

    try:
        for sname in wb.sheetnames:
            if sheet_name is not None and sname != sheet_name:
                continue
            if sheet_name is None and sname.strip().lower() in _IGNORED_SHEETS:
                continue

            ws = wb[sname]
            if (ws.max_row or 0) < 2:
                continue

            # Find header row within first 5 rows (usually row 1 for moving_lines).
            header_row_idx = None
            col_map: Dict[str, int] = {}
            header_vals: List[str] = []
            for r in range(1, min(ws.max_row or 1, 5) + 1):
                row_vals = [_norm_header(ws.cell(r, c).value) for c in range(1, min(ws.max_column or 1, 40) + 1)]
                candidate = _map_columns(row_vals)
                if "lat" in candidate and "lon" in candidate:
                    header_row_idx = r
                    col_map = candidate
                    header_vals = row_vals
                    break

            if header_row_idx is None:
                continue

            date_str, campaign, meta = _extract_sheet_metadata(ws, len(header_vals))
            waypoints: List[Waypoint] = []
            utc_offsets: List[float] = []

            for r in range(header_row_idx + 1, (ws.max_row or 0) + 1):
                def _cell(key: str) -> Any:
                    ci = col_map.get(key)
                    if ci is None:
                        return None
                    return ws.cell(r, ci + 1).value

                raw_lat_cell = _cell("lat")
                raw_lon_cell = _cell("lon")
                lat = _parse_lat_lon_cell(raw_lat_cell, is_lat=True)
                lon = _parse_lat_lon_cell(raw_lon_cell, is_lat=False)
                if lat is None or lon is None:
                    continue
                raw_lat_str = raw_lat_cell.strip() if isinstance(raw_lat_cell, str) else ""
                raw_lon_str = raw_lon_cell.strip() if isinstance(raw_lon_cell, str) else ""

                wp_num_f = _to_float(_cell("wp_number"))
                wp_num = int(round(wp_num_f)) if wp_num_f is not None else len(waypoints) + 1

                name_raw = _cell("name")
                name = str(name_raw).strip() if name_raw is not None else ""

                alt_m = _to_float(_cell("alt_m"))
                alt_kft = _to_float(_cell("alt_kft"))
                alt_ft = _to_float(_cell("alt_ft"))
                if alt_kft is None and alt_ft is not None:
                    alt_kft = alt_ft / 1000.0
                if alt_m is None and alt_kft is not None:
                    alt_m = alt_kft * 1000.0 / 3.28084
                if alt_kft is None and alt_m is not None:
                    alt_kft = alt_m * 3.28084 / 1000.0

                speed_ms = _to_float(_cell("speed_ms"))
                speed_kts = _to_float(_cell("speed_kts"))
                if speed_ms is None and speed_kts is not None:
                    speed_ms = speed_kts / 1.94384449246
                if speed_kts is None and speed_ms is not None:
                    speed_kts = speed_ms * 1.94384449246

                utc_h = _parse_time_hours(_cell("utc"))
                local_h = _parse_time_hours(_cell("local"))
                if utc_h is not None and local_h is not None:
                    utc_offsets.append(round(local_h - utc_h, 2))

                leg_t_h = _parse_time_hours(_cell("leg_time"))
                cum_t_h = _parse_time_hours(_cell("cum_time"))
                delay_min = _to_float(_cell("delay_min")) or 0.0
                climb_min = _to_float(_cell("climb_time"))
                turn_min = _to_float(_cell("turn_time"))

                comments_raw = _cell("comments")
                comments = str(comments_raw).strip() if comments_raw is not None else ""
                turn_type_raw = _cell("turn_type")
                turn_type = str(turn_type_raw).strip() if turn_type_raw is not None else ""

                waypoints.append(
                    Waypoint(
                        index=len(waypoints),
                        wp_number=wp_num,
                        name=name,
                        lat=lat,
                        lon=lon,
                        alt_m=alt_m,
                        alt_kft=alt_kft,
                        speed_ms=speed_ms,
                        speed_kts=speed_kts,
                        delay_min=delay_min,
                        utc_hours=utc_h,
                        local_hours=local_h,
                        leg_time_min=leg_t_h * 60.0 if leg_t_h is not None else None,
                        cum_time_min=cum_t_h * 60.0 if cum_t_h is not None else None,
                        dist_km=_to_float(_cell("dist_km")),
                        dist_nm=_to_float(_cell("dist_nm")),
                        cum_dist_nm=_to_float(_cell("cum_dist_nm")),
                        bearing_deg=_to_float(_cell("bearing")),
                        climb_time_min=climb_min,
                        turn_type=turn_type,
                        turn_time_min=turn_min,
                        headwind_kts=_to_float(_cell("headwind_kts")),
                        comments=comments,
                        raw_lat_str=raw_lat_str,
                        raw_lon_str=raw_lon_str,
                    )
                )

            if len(waypoints) < 2:
                continue

            utc_off = utc_offsets[0] if utc_offsets else None
            profile = br.match_platform(sname) or br.match_platform(p.stem)
            plans.append(
                FlightPlan(
                    name=sname,
                    source_path=str(p),
                    source_format="excel",
                    sheet_name=sname,
                    waypoints=waypoints,
                    date_str=date_str,
                    campaign=campaign,
                    utc_offset_hours=utc_off,
                    platform_name=profile.platform if profile else None,
                    metadata=meta,
                )
            )

        # Parse Special_points tab if present (drop_sonde, free_form, polygon)
        sp_sheet_name = next((s for s in wb.sheetnames if s.strip().lower() == "special_points"), None)
        if sp_sheet_name and plans:
            ws_sp = wb[sp_sheet_name]
            sp_list = _parse_special_points_sheet(ws_sp)
            for sp in sp_list:
                matched = [
                    pl for pl in plans
                    if not sp.aircraft_tab or pl.name.strip().lower() == sp.aircraft_tab.strip().lower()
                ]
                for pl in (matched or plans):
                    pl.special_points.append(sp)
    finally:
        wb.close()

    if not plans:
        raise ValueError(f"No valid flight plan sheets (with >=2 lat/lon waypoints) found in {p}")
    return plans


def _parse_special_points_sheet(ws: openpyxl.worksheet.worksheet.Worksheet) -> List[SpecialPoint]:
    """Parse moving_lines Special_points tab into SpecialPoint objects."""
    if (ws.max_row or 0) < 2:
        return []
    hdrs = [_norm_header(ws.cell(1, c).value) for c in range(1, min(ws.max_column or 1, 20) + 1)]
    idx_map: Dict[str, int] = {}
    for i, h in enumerate(hdrs):
        if h.startswith("label"):
            idx_map["label"] = i
        elif h.startswith("type"):
            idx_map["type"] = i
        elif "lat" in h:
            idx_map["lat"] = i
        elif "lon" in h:
            idx_map["lon"] = i
        elif "aircraft" in h:
            idx_map["aircraft"] = i
        elif "cumlegt" in h:
            idx_map["cum_time"] = i
        elif "legt" in h:
            idx_map["leg_time"] = i
        elif "legdist" in h:
            idx_map["leg_dist"] = i
        elif "comment" in h:
            idx_map["comment"] = i
        elif "nearestwp" in h:
            idx_map["nearest_wp"] = i
        elif "wpdist" in h:
            idx_map["wp_dist"] = i

    if "lat" not in idx_map or "lon" not in idx_map:
        return []

    out: List[SpecialPoint] = []
    for r in range(2, (ws.max_row or 0) + 1):
        def _sp_cell(k: str) -> Any:
            ci = idx_map.get(k)
            return ws.cell(r, ci + 1).value if ci is not None else None

        lat = _parse_lat_lon_cell(_sp_cell("lat"), is_lat=True)
        lon = _parse_lat_lon_cell(_sp_cell("lon"), is_lat=False)
        if lat is None or lon is None:
            continue
        label = str(_sp_cell("label") or f"SP{r - 1:02d}").strip()
        sp_type = str(_sp_cell("type") or "drop_sonde").strip().lower()
        aircraft = str(_sp_cell("aircraft") or "").strip()
        cum_h = _parse_time_hours(_sp_cell("cum_time"))
        leg_h = _parse_time_hours(_sp_cell("leg_time"))
        out.append(
            SpecialPoint(
                label=label,
                sp_type=sp_type,
                lat=lat,
                lon=lon,
                aircraft_tab=aircraft,
                cum_time_min=cum_h * 60.0 if cum_h is not None else None,
                leg_time_min=leg_h * 60.0 if leg_h is not None else None,
                leg_dist_km=_to_float(_sp_cell("leg_dist")),
                comment=str(_sp_cell("comment") or "").strip(),
                nearest_wp=str(_sp_cell("nearest_wp") or "").strip(),
                nearest_wp_dist_km=_to_float(_sp_cell("wp_dist")),
            )
        )
    return out
