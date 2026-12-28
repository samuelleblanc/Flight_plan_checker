"""Generate a proposed, cleaned-up FlightPlan and `_proposed.xlsx` workbook."""

from __future__ import annotations

import copy
import datetime as dt
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import openpyxl
from openpyxl.styles import Font, PatternFill

from .airspace.faacifp import FAACIFPDatabase
from .checks import run_checks
from .checks.fir_check import is_meaningful_named_waypoint
from .loaders import compute_legs
from .models import CheckConfig, CheckReport, FIRCrossing, FlightPlan, PlatformProfile, Waypoint
from .movinglines_bridge import MovingLinesBridge


_FORBIDDEN_INITIAL = {"N", "S", "E", "W", "H"}
_FILL_HDR = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
_FILL_MOD = PatternFill(start_color="FEF9C3", end_color="FEF9C3", fill_type="solid")
_FILL_NEW = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")
_FONT_HDR = Font(color="FFFFFF", bold=True)


@dataclass
class ProposedChange:
    wp_name: str
    action: str  # "RENAMED", "ROUNDED", "INSERTED_FIR", "INSERTED_MIDPOINT", "ALTITUDE_SNAPPED", "RETIMED"
    detail: str


def _round_tenth_min(deg: float) -> float:
    return round(deg * 600.0) / 600.0


def _gc_intermediate(lat1: float, lon1: float, lat2: float, lon2: float, frac: float) -> Tuple[float, float]:
    """Spherical linear interpolation (slerp) along great circle."""
    p1, l1 = math.radians(lat1), math.radians(lon1)
    p2, l2 = math.radians(lat2), math.radians(lon2)
    x1, y1, z1 = math.cos(p1) * math.cos(l1), math.cos(p1) * math.sin(l1), math.sin(p1)
    x2, y2, z2 = math.cos(p2) * math.cos(l2), math.cos(p2) * math.sin(l2), math.sin(p2)
    dot = max(-1.0, min(1.0, x1 * x2 + y1 * y2 + z1 * z2))
    omega = math.acos(dot)
    if omega < 1e-9:
        return lat1 + frac * (lat2 - lat1), lon1 + frac * (lon2 - lon1)
    so = math.sin(omega)
    a = math.sin((1.0 - frac) * omega) / so
    b = math.sin(frac * omega) / so
    x = a * x1 + b * x2
    y = a * y1 + b * y2
    z = a * z1 + b * z2
    return math.degrees(math.atan2(z, math.hypot(x, y))), math.degrees(math.atan2(y, x))


def _unique_name(candidate: str, used: set[str], prefix: str = "X") -> str:
    cand = candidate.strip().upper()[:5]
    if cand and cand not in used and cand[0] not in _FORBIDDEN_INITIAL:
        used.add(cand)
        return cand
    if cand and cand[0] in _FORBIDDEN_INITIAL:
        alt = (prefix + cand[1:])[:5]
        if alt not in used and alt[0] not in _FORBIDDEN_INITIAL:
            used.add(alt)
            return alt
    for i in range(1, 100):
        name = f"{prefix}{i:02d}"[:5]
        if name not in used:
            used.add(name)
            return name
    return cand


def propose_flight_plan(
    plan: FlightPlan,
    report: CheckReport,
    config: Optional[CheckConfig] = None,
    bridge: Optional[MovingLinesBridge] = None,
    faacifp: Optional[FAACIFPDatabase] = None,
) -> Tuple[FlightPlan, List[ProposedChange]]:
    """Create a modified copy of ``plan`` that resolves detected naming, rounding, FIR, leg-spacing, and altitude issues."""
    cfg = config or CheckConfig()
    br = bridge or MovingLinesBridge(movinglines_dir=cfg.movinglines_dir)
    if faacifp is None and cfg.use_faacifp and br.faacifp_path:
        faacifp = FAACIFPDatabase(br.faacifp_path)
        faacifp.load_fixes()

    platform: Optional[PlatformProfile] = report.platform or br.match_platform(plan.platform_name or plan.name)
    changes: List[ProposedChange] = []
    wps: List[Waypoint] = [copy.deepcopy(w) for w in plan.waypoints]

    used_names: set[str] = set()
    name_map: Dict[str, str] = {}

    # 1. Fix waypoint names (published fix aliases + forbidden N/S/E/W/H initial) & round custom coords
    for i, wp in enumerate(wps):
        orig_name = (wp.name or "").strip()
        uname = orig_name.upper()
        is_pub = bool(uname and faacifp is not None and faacifp.is_published_fix(uname, wp.lat, wp.lon, max_dist_nm=5.0))

        # Keep consistent rename for round-trip/repeated points
        if uname in name_map:
            wp.name = name_map[uname]
        elif not is_pub and faacifp is not None:
            near_pub = faacifp.nearest_fix(wp.lat, wp.lon, max_dist_nm=1.0)
            if near_pub is not None and near_pub[0].ident != uname:
                fx = near_pub[0]
                wp.name = fx.ident
                wp.lat = fx.lat
                wp.lon = fx.lon
                name_map[uname] = fx.ident
                used_names.add(fx.ident)
                is_pub = True
                changes.append(ProposedChange(fx.ident, "RENAMED", f"Replaced alias '{orig_name}' with published {fx.fix_type} '{fx.ident}'."))

        if not is_pub:
            cur_u = (wp.name or "").strip().upper()
            if not cur_u:
                new_n = _unique_name(f"WP{i + 1:02d}", used_names, prefix="P")
                wp.name = new_n
                changes.append(ProposedChange(new_n, "RENAMED", f"Assigned name '{new_n}' to unnamed WP #{i + 1}."))
            elif cur_u[0] in _FORBIDDEN_INITIAL and cur_u not in name_map:
                new_n = _unique_name(cur_u, used_names, prefix="X")
                wp.name = new_n
                name_map[cur_u] = new_n
                changes.append(ProposedChange(new_n, "RENAMED", f"Renamed '{orig_name}' -> '{new_n}' (removed forbidden initial '{cur_u[0]}')."))
            else:
                used_names.add(cur_u)

            # Round non-published waypoint coordinates to 0.1 arcminute (DDD MM.M)
            rlat = _round_tenth_min(wp.lat)
            rlon = _round_tenth_min(wp.lon)
            if abs(rlat - wp.lat) > 1e-4 or abs(rlon - wp.lon) > 1e-4:
                changes.append(
                    ProposedChange(
                        wp.display_name,
                        "ROUNDED",
                        f"Rounded ({wp.lat:.4f}, {wp.lon:.4f}) -> ({rlat:.4f}, {rlon:.4f}) [DDD MM.M].",
                    )
                )
                wp.lat = rlat
                wp.lon = rlon
        else:
            used_names.add(wp.name.upper())

    # 2. Insert named waypoints at FIR crossings lacking a named waypoint within tolerance
    crossings_by_leg: Dict[int, List[FIRCrossing]] = {}
    for c in report.fir_crossings:
        if not c.has_named_waypoint:
            crossings_by_leg.setdefault(c.leg_index, []).append(c)

    new_wps: List[Waypoint] = []
    fir_seq = 1
    for i in range(len(wps) - 1):
        a = wps[i]
        b = wps[i + 1]
        new_wps.append(a)

        leg_crossings = crossings_by_leg.get(i, [])
        if leg_crossings:
            # Sort along leg from a -> b
            leg_crossings.sort(key=lambda c: br.spherical_dist_nm(a.lat, a.lon, c.lat, c.lon))
            for c in leg_crossings:
                # Skip if already very close to a or b
                if br.spherical_dist_nm(a.lat, a.lon, c.lat, c.lon) < 2.0:
                    continue
                if br.spherical_dist_nm(b.lat, b.lon, c.lat, c.lon) < 2.0:
                    continue

                if c.suggested_fix and c.suggested_fix[3] <= cfg.fir_wp_tolerance_nm:
                    sid, slat, slon, _ = c.suggested_fix
                    wp_n = sid if sid not in used_names else _unique_name(f"F{fir_seq:02d}", used_names, prefix="F")
                    used_names.add(wp_n)
                    ilat, ilon = slat, slon
                    note = f"Published fix {sid} at {c.from_fir or 'OUT'}->{c.to_fir or 'OUT'} FIR boundary"
                else:
                    wp_n = _unique_name(f"F{fir_seq:02d}", used_names, prefix="F")
                    fir_seq += 1
                    ilat, ilon = _round_tenth_min(c.lat), _round_tenth_min(c.lon)
                    sug_txt = f" (near {c.suggested_fix[0]} {c.suggested_fix[3]:.1f} NM)" if c.suggested_fix else ""
                    note = f"FIR crossing {c.from_fir or 'OUT'}->{c.to_fir or 'OUT'}{sug_txt}"

                alt_m = b.effective_alt_m if b.effective_alt_m is not None else a.effective_alt_m
                spd_ms = b.speed_ms if b.speed_ms is not None else a.speed_ms
                ins = Waypoint(
                    index=0,
                    name=wp_n,
                    lat=ilat,
                    lon=ilon,
                    alt_m=alt_m,
                    alt_kft=(alt_m * 3.28084 / 1000.0) if alt_m is not None else None,
                    speed_ms=spd_ms,
                    speed_kts=(spd_ms * 1.94384449246) if spd_ms is not None else None,
                    turn_type="Flyby",
                    comments=note,
                    raw_extra={"proposed_status": "INSERTED"},
                )
                new_wps.append(ins)
                changes.append(ProposedChange(wp_n, "INSERTED_FIR", f"Inserted {wp_n} at ({ilat:.4f}, {ilon:.4f}) for {c.from_fir or 'OUT'}->{c.to_fir or 'OUT'}."))

    new_wps.append(wps[-1])
    wps = new_wps

    # 3. Split legs > max_leg_dist_nm (default 450 NM) with intermediate great-circle waypoints
    spaced_wps: List[Waypoint] = []
    mid_seq = 1
    for i in range(len(wps) - 1):
        a, b = wps[i], wps[i + 1]
        spaced_wps.append(a)
        d_nm = br.spherical_dist_nm(a.lat, a.lon, b.lat, b.lon)
        if d_nm > cfg.max_leg_dist_nm:
            n_seg = int(math.ceil(d_nm / (cfg.max_leg_dist_nm * 0.9)))
            for k in range(1, n_seg):
                frac = k / n_seg
                mlat, mlon = _gc_intermediate(a.lat, a.lon, b.lat, b.lon, frac)
                mlat, mlon = _round_tenth_min(mlat), _round_tenth_min(mlon)
                wp_n = _unique_name(f"M{mid_seq:02d}", used_names, prefix="M")
                mid_seq += 1
                alt_m = b.effective_alt_m if b.effective_alt_m is not None else a.effective_alt_m
                spd_ms = b.speed_ms if b.speed_ms is not None else a.speed_ms
                ins = Waypoint(
                    index=0,
                    name=wp_n,
                    lat=mlat,
                    lon=mlon,
                    alt_m=alt_m,
                    alt_kft=(alt_m * 3.28084 / 1000.0) if alt_m is not None else None,
                    speed_ms=spd_ms,
                    speed_kts=(spd_ms * 1.94384449246) if spd_ms is not None else None,
                    turn_type="Flyby",
                    comments=f"Intermediate ~1hr spacing point ({d_nm:.0f} NM leg split)",
                    raw_extra={"proposed_status": "INSERTED"},
                )
                spaced_wps.append(ins)
                changes.append(ProposedChange(wp_n, "INSERTED_MIDPOINT", f"Inserted {wp_n} at ({mlat:.4f}, {mlon:.4f}) to split {d_nm:.1f} NM leg."))
    spaced_wps.append(wps[-1])
    wps = spaced_wps

    # 4. Snap level cruise altitudes to ATC hemispheric odd/even rule
    use_atc = cfg.force_atc_alt_rule if cfg.force_atc_alt_rule is not None else (
        platform.atc_altitude_rule if platform is not None else ((plan.max_alt_ft or 0.0) >= 18000.0)
    )
    if use_atc:
        for i in range(len(wps) - 1):
            a, b = wps[i], wps[i + 1]
            a_ft, b_ft = a.effective_alt_ft, b.effective_alt_ft
            if a_ft is None or b_ft is None or abs(b_ft - a_ft) > 500.0:
                continue
            d_nm = br.spherical_dist_nm(a.lat, a.lon, b.lat, b.lon)
            if d_nm < 10.0 or b_ft < cfg.alt_rule_min_ft or b_ft > 41000.0:
                continue
            brng = br.bearing_deg(a.lat, a.lon, b.lat, b.lon)
            target_ft = br.atc_snap_alt_ft(b_ft, brng)
            if abs(target_ft - b_ft) > cfg.alt_rule_tolerance_ft:
                # Only adjust non-terminal waypoints; snap b (and a if a was already at cruise)
                b.alt_kft = target_ft / 1000.0
                b.alt_m = target_ft / 3.28084
                changes.append(
                    ProposedChange(
                        b.display_name,
                        "ALTITUDE_SNAPPED",
                        f"Snapped cruise alt {b_ft:.0f} ft -> {target_ft:.0f} ft for {brng:.0f}°T heading.",
                    )
                )

    # 5. Re-index and recalculate realistic timing, distances, bearings, and speeds
    for idx, w in enumerate(wps):
        w.index = idx
        w.wp_number = idx + 1

    start_utc = wps[0].utc_hours if wps[0].utc_hours is not None else 12.0
    utc_off = plan.utc_offset_hours
    wps[0].utc_hours = start_utc
    if utc_off is not None:
        wps[0].local_hours = start_utc + utc_off
    wps[0].dist_km = 0.0
    wps[0].dist_nm = 0.0
    wps[0].cum_dist_nm = 0.0
    wps[0].leg_time_min = 0.0
    wps[0].cum_time_min = 0.0

    cum_nm = 0.0
    for i in range(len(wps) - 1):
        a, b = wps[i], wps[i + 1]
        d_km = br.spherical_dist_km(a.lat, a.lon, b.lat, b.lon)
        d_nm = d_km / 1.852
        brng = br.bearing_deg(a.lat, a.lon, b.lat, b.lon) if d_km > 1e-6 else 0.0
        a.bearing_deg = brng

        alt_a_m = a.effective_alt_m or 0.0
        alt_b_m = b.effective_alt_m or alt_a_m
        # Realistic TAS from platform.txt or existing speed capped to platform max
        spd_ms = b.speed_ms or br.expected_speed_ms(0.5 * (alt_a_m + alt_b_m), profile=platform) or 230.0
        if platform and platform.max_speed_ms:
            spd_ms = min(spd_ms, platform.max_speed_ms)
        b.speed_ms = spd_ms
        b.speed_kts = spd_ms * 1.94384449246

        cruise_min = (d_km / max(spd_ms / 1000.0, 0.02)) / 60.0
        climb_min = br.calc_climb_time_min(alt_a_m, alt_b_m, profile=platform) if abs(alt_b_m - alt_a_m) > 150.0 else 0.0
        leg_min = max(cruise_min, climb_min) + (b.delay_min or 0.0)

        b.dist_km = d_km
        b.dist_nm = d_nm
        cum_nm += d_nm
        b.cum_dist_nm = cum_nm
        b.leg_time_min = leg_min
        b.cum_time_min = (a.cum_time_min or 0.0) + leg_min
        b.climb_time_min = climb_min
        if a.utc_hours is not None:
            b.utc_hours = a.utc_hours + leg_min / 60.0
            if utc_off is not None:
                b.local_hours = b.utc_hours + utc_off

    proposed = FlightPlan(
        name=plan.name,
        source_path=plan.source_path,
        source_format="excel",
        waypoints=wps,
        special_points=list(plan.special_points),
        date_str=plan.date_str,
        campaign=plan.campaign,
        utc_offset_hours=plan.utc_offset_hours,
        platform_name=plan.platform_name,
        sheet_name=plan.sheet_name,
        metadata=dict(plan.metadata),
    )
    compute_legs(proposed, bridge=br)
    return proposed, changes


def export_proposed_excel(
    proposed: FlightPlan,
    changes: List[ProposedChange],
    output_path: str | Path,
) -> Path:
    """Write ``proposed`` FlightPlan as a clean moving_lines-compatible `_proposed.xlsx` workbook."""
    p = Path(output_path)
    p.parent.mkdir(parents=True, exist_ok=True)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = (proposed.sheet_name or proposed.name or "FlightPath")[:31]

    headers = [
        "WP", "Lat\n[+-90]", "Lon\n[+-180]", "Speed\n[m/s]", "delayT\n[min]",
        "Altitude\n[m]", "CumLegT\n[hh:mm]", "UTC\n[hh:mm]", "LocalT\n[hh:mm]",
        "LegT\n[hh:mm]", "Dist\n[km]", "CumDist\n[km]", "Dist\n[Nmi]",
        "CumDist\n[Nmi]", "Speed\n[kt]", "Altitude\n[kft]", "SZA\n[deg]",
        "AZI\n[deg]", "Bearing\n[deg]", "ClimbT\n[min]", "Comments",
        "WP names", "HdWind\n[kt]", "HdWind\n[m/s]", "Turn type",
        "TurnT\n[min]", "TimePt\n[hh:mm]",
    ]
    ws.append(headers)
    for c_idx in range(1, len(headers) + 1):
        ws.cell(1, c_idx).fill = _FILL_HDR
        ws.cell(1, c_idx).font = _FONT_HDR

    # moving_lines metadata block
    if proposed.date_str:
        ws.cell(1, 28, proposed.date_str)
    if proposed.campaign:
        ws.cell(1, 29, proposed.campaign)
    ws.cell(1, 30, "Created with")
    ws.cell(2, 30, "moving_lines")
    ws.cell(3, 30, "fpcheck_proposed")

    cum_km = 0.0
    for w in proposed.waypoints:
        d_km = w.dist_km or 0.0
        cum_km += d_km
        ws.append([
            w.wp_number or (w.index + 1),
            round(w.lat, 5),
            round(w.lon, 5),
            round(w.speed_ms, 2) if w.speed_ms is not None else None,
            w.delay_min,
            round(w.effective_alt_m, 1) if w.effective_alt_m is not None else None,
            (w.cum_time_min / (24.0 * 60.0)) if w.cum_time_min is not None else None,
            (w.utc_hours / 24.0) if w.utc_hours is not None else None,
            (w.local_hours / 24.0) if w.local_hours is not None else None,
            (w.leg_time_min / (24.0 * 60.0)) if w.leg_time_min is not None else None,
            round(d_km, 2),
            round(cum_km, 2),
            round(w.dist_nm or 0.0, 2),
            round(w.cum_dist_nm or 0.0, 2),
            round(w.effective_speed_kts, 1) if w.effective_speed_kts is not None else None,
            round(w.alt_kft, 3) if w.alt_kft is not None else None,
            None,
            None,
            round(w.bearing_deg, 1) if w.bearing_deg is not None else None,
            round(w.climb_time_min, 2) if w.climb_time_min is not None else 0.0,
            w.comments,
            w.name,
            w.headwind_kts or 0.0,
            0.0,
            w.turn_type or "Flyby",
            w.turn_time_min or 0.0,
            None,
        ])
        r = ws.max_row
        for col_i in (7, 8, 9, 10):
            ws.cell(r, col_i).number_format = "hh:mm"
        if w.raw_extra.get("proposed_status") == "INSERTED":
            ws.cell(r, 22).fill = _FILL_NEW

    ws.freeze_panes = "A2"

    # Proposed_Changes summary sheet
    wc = wb.create_sheet("Proposed_Changes")
    wc.append(["WP", "Action", "Detail"])
    for c_idx in range(1, 4):
        wc.cell(1, c_idx).fill = _FILL_HDR
        wc.cell(1, c_idx).font = _FONT_HDR
    for ch in changes:
        wc.append([ch.wp_name, ch.action, ch.detail])
        if ch.action.startswith("INSERTED"):
            wc.cell(wc.max_row, 2).fill = _FILL_NEW
        else:
            wc.cell(wc.max_row, 2).fill = _FILL_MOD
    wc.column_dimensions["A"].width = 14
    wc.column_dimensions["B"].width = 20
    wc.column_dimensions["C"].width = 72
    wc.freeze_panes = "A2"

    wb.save(p)
    wb.close()
    return p
