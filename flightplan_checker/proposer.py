"""Generate a proposed, cleaned-up FlightPlan and `_proposed.xlsx` workbook."""

from __future__ import annotations

import copy
import datetime as dt
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import openpyxl
from openpyxl.styles import Font, PatternFill
from shapely.geometry import LineString, Point
from shapely.ops import unary_union

from .airspace.faacifp import FAACIFPDatabase
from .airspace.geometry_utils import leg_linestring_lonlat, nm_to_deg_approx
from .checks.altitude_check import _NAT_OCEANIC_FIRS
from .checks.fir_check import is_meaningful_named_waypoint, run_fir_check
from .checks.waypoint_check import is_forbidden_numbered_waypoint
from .loaders import compute_legs
from .models import (
    AirspaceZone,
    CheckConfig,
    CheckReport,
    FIRCrossing,
    FlightPlan,
    PlatformProfile,
    Waypoint,
)
from .movinglines_bridge import MovingLinesBridge


_FORBIDDEN_INITIAL = {"N", "S", "E", "W", "H"}
_FILL_HDR = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
_FILL_MOD = PatternFill(start_color="FEF9C3", end_color="FEF9C3", fill_type="solid")
_FILL_NEW = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")
_FONT_HDR = Font(color="FFFFFF", bold=True)


@dataclass
class ProposedChange:
    wp_name: str
    action: str  # "RENAMED", "ROUNDED", "INSERTED_FIR", "INSERTED_MIDPOINT", "INSERTED_DETOUR", "INSERTED_TOC", "INSERTED_TOD", "ALTITUDE_SNAPPED", "RETIMED", "DETOUR_SKIPPED"
    detail: str


@dataclass
class ProposalOptions:
    """User-selectable options controlling how propose_flight_plan modifies a flight plan."""

    fix_airport_elevations: bool = True
    fix_forbidden_names: bool = True
    rename_prefix: str = "X"
    replace_published_aliases: bool = True
    rounding_mode: str = "tenth_min"  # "whole_min", "tenth_min", "none"
    preserve_exact_waypoints: List[str] = field(default_factory=list)
    avoid_airspace_names: List[str] = field(default_factory=list)
    airspace_detour_buffer_nm: float = 4.0
    fir_mode: str = "insert"  # "snap_published", "insert", "none"
    fir_snap_max_nm: float = 25.0
    split_long_legs: bool = True
    max_leg_dist_nm: Optional[float] = None
    fix_climb_descent_buffers: bool = False
    target_climb_buffer_min: float = 23.0
    enforce_canadian_fl290: bool = True
    enforce_nat_fl430: bool = False
    snap_hemispheric_alt: Optional[bool] = None
    shift_takeoff_for_curfew: bool = False


def _round_tenth_min(deg: float) -> float:
    return round(deg * 600.0) / 600.0


def _round_whole_min(deg: float) -> float:
    return round(deg * 60.0) / 60.0


def _round_coord(deg: float, mode: str) -> float:
    if mode == "whole_min":
        return _round_whole_min(deg)
    if mode == "none":
        return deg
    return _round_tenth_min(deg)


def _sanitize_prefix(prefix: str) -> str:
    cleaned = "".join(ch for ch in (prefix or "").strip().upper() if ch.isalnum())
    if not cleaned or cleaned[0] in _FORBIDDEN_INITIAL:
        return "X"
    return cleaned[:2]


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
    pfx = _sanitize_prefix(prefix)
    cand = candidate.strip().upper()[:5]
    if cand and cand not in used and not is_forbidden_numbered_waypoint(cand):
        used.add(cand)
        return cand
    if cand and is_forbidden_numbered_waypoint(cand):
        alt = (pfx + cand[1:])[:5]
        if alt not in used and not is_forbidden_numbered_waypoint(alt):
            used.add(alt)
            return alt
    for i in range(1, 100):
        name = f"{pfx}{i:02d}"[:5]
        if name not in used:
            used.add(name)
            return name
    return cand


def _extract_intersection_points(geom) -> List[Point]:
    if geom.is_empty:
        return []
    gt = geom.geom_type
    if gt == "Point":
        return [geom]
    if gt == "MultiPoint":
        return list(geom.geoms)
    if gt in {"LineString", "LinearRing"}:
        return [Point(c[0], c[1]) for c in geom.coords]
    if gt in {"MultiLineString", "GeometryCollection", "Polygon", "MultiPolygon"}:
        pts: List[Point] = []
        sub = getattr(geom, "geoms", None)
        if sub is not None:
            for g in sub:
                pts.extend(_extract_intersection_points(g))
        elif hasattr(geom, "exterior"):
            pts.extend(Point(c[0], c[1]) for c in geom.exterior.coords)
        return pts
    return []


def _shortcut_polyline(
    pts: List[Tuple[float, float]],
    avoid_geom,
) -> List[Tuple[float, float]]:
    """Greedy line-of-sight simplification keeping every segment disjoint from ``avoid_geom``."""
    if len(pts) <= 2:
        return pts
    out = [pts[0]]
    cur = 0
    while cur < len(pts) - 1:
        chosen = cur + 1
        for nxt in range(len(pts) - 1, cur, -1):
            seg = LineString([pts[cur], pts[nxt]])
            if not seg.intersects(avoid_geom):
                chosen = nxt
                break
        out.append(pts[chosen])
        cur = chosen
    return out


def _polyline_dist_nm(pts: List[Tuple[float, float]], br: MovingLinesBridge) -> float:
    return sum(
        br.spherical_dist_nm(pts[i][1], pts[i][0], pts[i + 1][1], pts[i + 1][0])
        for i in range(len(pts) - 1)
    )


def _compute_lateral_detour(
    a: Waypoint,
    b: Waypoint,
    zones: List[AirspaceZone],
    buffer_nm: float,
    br: MovingLinesBridge,
    _depth: int = 0,
) -> Tuple[List[Tuple[float, float, str]], Optional[str]]:
    """Compute a shorter CW/CCW lateral detour around ``zones`` intersecting leg ``a -> b``."""
    if not zones or abs(b.lon - a.lon) > 180.0:
        return [], None
    ls = leg_linestring_lonlat(a.lat, a.lon, b.lat, b.lon)
    hitting_zones = [z for z in zones if z.geometry is not None and not z.geometry.is_empty and z.geometry.intersects(ls)]
    if not hitting_zones:
        return [], None

    pa = Point(a.lon, a.lat)
    pb = Point(b.lon, b.lat)
    all_obs_geoms = [z.geometry for z in zones if z.geometry is not None and not z.geometry.is_empty]
    obs_union = unary_union(all_obs_geoms)
    if not obs_union.is_valid:
        obs_union = obs_union.buffer(0)

    if obs_union.contains(pa) or obs_union.contains(pb):
        return [], "Start/end waypoint lies inside airspace; requires ATC clearance or airport SID/STAR."

    mid_lat = 0.5 * (a.lat + b.lat)
    # Choose the largest buffer that still keeps both endpoints outside the padded union of hit zones.
    hit_obs = unary_union([z.geometry for z in hitting_zones])
    if not hit_obs.is_valid:
        hit_obs = hit_obs.buffer(0)

    candidates_nm = [max(0.1, buffer_nm), 2.0, 1.0, 0.4, 0.1]
    padded_poly = None
    for bnm in candidates_nm:
        if bnm > max(0.1, buffer_nm):
            continue
        p = obs_union.buffer(nm_to_deg_approx(bnm, mid_lat))
        if not p.is_valid:
            p = p.buffer(0)
        if not p.contains(pa) and not p.contains(pb):
            padded_poly = p
            break
    if padded_poly is None:
        # Try buffering only the hitting obstacle(s) if an unrelated nearby zone enclosed an endpoint
        for bnm in candidates_nm:
            if bnm > max(0.1, buffer_nm):
                continue
            p = hit_obs.buffer(nm_to_deg_approx(bnm, mid_lat))
            if not p.is_valid:
                p = p.buffer(0)
            if not p.contains(pa) and not p.contains(pb):
                padded_poly = p
                break
    if padded_poly is None:
        return [], "Endpoint sits too close to airspace boundary to route laterally with buffer."

    # Pick the component polygon that intersects the leg first (nearest to a)
    comps = list(padded_poly.geoms) if padded_poly.geom_type == "MultiPolygon" else [padded_poly]
    hit_comps = [c for c in comps if c.geom_type == "Polygon" and c.intersects(ls)]
    if not hit_comps:
        return [], None

    def _first_proj(poly) -> float:
        pts = _extract_intersection_points(ls.intersection(poly))
        if not pts:
            return float("inf")
        return min(ls.project(p) for p in pts)

    poly = min(hit_comps, key=_first_proj)
    inter = ls.intersection(poly)
    inter_pts = _extract_intersection_points(inter)
    if not inter_pts:
        return [], None
    inter_pts.sort(key=lambda p: ls.project(p))
    p_in, p_out = inter_pts[0], inter_pts[-1]

    ring = list(poly.exterior.coords)[:-1]
    n = len(ring)
    if n < 3:
        return [], None

    idx_in = min(range(n), key=lambda i: (ring[i][0] - p_in.x) ** 2 + (ring[i][1] - p_in.y) ** 2)
    idx_out = min(range(n), key=lambda i: (ring[i][0] - p_out.x) ** 2 + (ring[i][1] - p_out.y) ** 2)

    def _walk(step: int) -> List[Tuple[float, float]]:
        arc = [ring[idx_in]]
        cur = idx_in
        for _ in range(n):
            if cur == idx_out:
                break
            cur = (cur + step) % n
            arc.append(ring[cur])
        return arc

    obs_check = obs_union.buffer(nm_to_deg_approx(0.25, mid_lat))
    if obs_check.contains(pa) or obs_check.contains(pb):
        obs_check = obs_union

    direct_nm = br.spherical_dist_nm(a.lat, a.lon, b.lat, b.lon)
    zone_names = sorted({z.name for z in hitting_zones})
    zone_label = "/".join(zone_names[:3]) + ("+" if len(zone_names) > 3 else "")

    best_path: Optional[List[Tuple[float, float]]] = None
    best_added = float("inf")

    for step in (1, -1):
        raw_path = [(a.lon, a.lat)] + _walk(step) + [(b.lon, b.lat)]
        simp = _shortcut_polyline(raw_path, obs_check)
        # Verify disjointness from all unbuffered obstacle polygons at this altitude
        bad_seg_idx = [
            i for i in range(len(simp) - 1)
            if LineString([simp[i], simp[i + 1]]).intersects(obs_union)
        ]
        if bad_seg_idx:
            if _depth < 1:
                repaired = [simp[0]]
                failed = False
                for i in range(len(simp) - 1):
                    if i in bad_seg_idx:
                        wa = Waypoint(0, simp[i][1], simp[i][0], name="TMP")
                        wb = Waypoint(0, simp[i + 1][1], simp[i + 1][0], name="TMP")
                        sub_pts, sub_err = _compute_lateral_detour(wa, wb, zones, buffer_nm, br, _depth=_depth + 1)
                        if sub_err or not sub_pts:
                            failed = True
                            break
                        repaired.extend((lo, la) for la, lo, _ in sub_pts)
                    repaired.append(simp[i + 1])
                if failed:
                    continue
                simp = _shortcut_polyline(repaired, obs_union)
                if any(LineString([simp[i], simp[i + 1]]).intersects(obs_union) for i in range(len(simp) - 1)):
                    continue
            else:
                continue

        added = _polyline_dist_nm(simp, br) - direct_nm
        if added < best_added:
            best_added = added
            best_path = simp

    if best_path is None:
        return [], f"Unable to find unobstructed lateral detour around {zone_label}."
    if best_added > 300.0:
        return [], f"Detour around {zone_label} exceeds 300 NM (+{best_added:.0f} NM); consider altitude change or ATC clearance."

    internal = best_path[1:-1]
    return [(lat, lon, f"Detour around {zone_label} (+{best_added:.1f} NM)") for lon, lat in internal], None


def _detour_waypoints_clear(
    a: Waypoint,
    b: Waypoint,
    pts: List[Tuple[float, float]],
    obs_union,
) -> bool:
    chain = [(a.lon, a.lat)] + pts + [(b.lon, b.lat)]
    return all(not LineString([chain[i], chain[i + 1]]).intersects(obs_union) for i in range(len(chain) - 1))


def _resolve_firs_for_midpoint(lat: float, lon: float, checked_firs) -> List[str]:
    if not checked_firs:
        return []
    pt = Point(lon, lat)
    return [fz.code.upper() for fz in checked_firs if fz.geometry is not None and fz.geometry.contains(pt)]


def propose_flight_plan(
    plan: FlightPlan,
    report: CheckReport,
    config: Optional[CheckConfig] = None,
    bridge: Optional[MovingLinesBridge] = None,
    faacifp: Optional[FAACIFPDatabase] = None,
    options: Optional[ProposalOptions] = None,
) -> Tuple[FlightPlan, List[ProposedChange]]:
    """Create a modified copy of ``plan`` resolving selected naming, rounding, airspace, FIR, spacing, buffer, altitude, and curfew issues."""
    opts = options or ProposalOptions()
    cfg = config or CheckConfig()
    br = bridge or MovingLinesBridge(movinglines_dir=cfg.movinglines_dir)
    if faacifp is None and cfg.use_faacifp and br.faacifp_path:
        faacifp = FAACIFPDatabase(br.faacifp_path)
        faacifp.load_fixes()

    platform: Optional[PlatformProfile] = report.platform or br.match_platform(plan.platform_name or plan.name)
    changes: List[ProposedChange] = []
    wps: List[Waypoint] = [copy.deepcopy(w) for w in plan.waypoints]
    if not wps:
        return copy.deepcopy(plan), changes

    rename_prefix = _sanitize_prefix(opts.rename_prefix)
    preserve_exact = {n.strip().upper() for n in opts.preserve_exact_waypoints if n and n.strip()}
    used_names: set[str] = set()
    name_map: Dict[str, str] = {}

    # 1. Fix departure/arrival airport elevations
    if opts.fix_airport_elevations:
        for role_idx, role_label, codes, cfg_elev in [
            (0, "Departure", {"DEPARTURE_ALT_MISMATCH", "DEPARTURE_ALT_MISSING"}, cfg.departure_alt_ft),
            (len(wps) - 1, "Arrival", {"ARRIVAL_ALT_MISMATCH", "ARRIVAL_ALT_MISSING"}, cfg.arrival_alt_ft),
        ]:
            matched_f = next((f for f in report.findings if f.code in codes), None)
            if matched_f is None:
                continue
            elev_ft = matched_f.details.get("airport_elev_ft") if matched_f.details else None
            if elev_ft is None:
                elev_ft = cfg_elev
            if elev_ft is None and faacifp is not None:
                wp_ref = wps[role_idx]
                ident = (wp_ref.name or "").strip().upper()
                if ident in faacifp.airports and faacifp.airports[ident].elevation_ft is not None:
                    elev_ft = faacifp.airports[ident].elevation_ft
                else:
                    near_ap = faacifp.nearest_airport(wp_ref.lat, wp_ref.lon, max_dist_nm=10.0)
                    if near_ap is not None and near_ap[0].elevation_ft is not None:
                        elev_ft = near_ap[0].elevation_ft
            if elev_ft is not None:
                wp_t = wps[role_idx]
                old_ft = wp_t.effective_alt_ft
                if old_ft is None or abs(old_ft - elev_ft) > 1.0:
                    wp_t.alt_kft = elev_ft / 1000.0
                    wp_t.alt_m = elev_ft / 3.28084
                    old_txt = f"{old_ft:.0f} ft" if old_ft is not None else "unset"
                    changes.append(
                        ProposedChange(
                            wp_t.display_name,
                            "ALTITUDE_SNAPPED",
                            f"Set {role_label.lower()} elevation {old_txt} -> {elev_ft:.0f} ft MSL.",
                        )
                    )

    # 2. Fix waypoint names (published fix aliases + forbidden N/S/E/W/H initial) & round custom coords
    for i, wp in enumerate(wps):
        orig_name = (wp.name or "").strip()
        uname = orig_name.upper()
        is_pub = bool(uname and faacifp is not None and faacifp.is_published_fix(uname, wp.lat, wp.lon, max_dist_nm=5.0))

        # Keep consistent rename for round-trip/repeated points
        if uname in name_map:
            wp.name = name_map[uname]
        elif opts.replace_published_aliases and not is_pub and faacifp is not None:
            near_pub = faacifp.nearest_fix(wp.lat, wp.lon, max_dist_nm=1.0)
            if near_pub is not None and near_pub[0].ident != uname:
                fx = near_pub[0]
                wp.name = fx.ident
                wp.lat = fx.lat
                wp.lon = fx.lon
                name_map[uname] = fx.ident
                used_names.add(fx.ident)
                is_pub = True
                changes.append(
                    ProposedChange(
                        fx.ident,
                        "RENAMED",
                        f"Replaced alias '{orig_name}' with published {fx.fix_type} '{fx.ident}'.",
                    )
                )

        if not is_pub:
            cur_u = (wp.name or "").strip().upper()
            if not cur_u:
                new_n = _unique_name(f"WP{i + 1:02d}", used_names, prefix="P")
                wp.name = new_n
                changes.append(ProposedChange(new_n, "RENAMED", f"Assigned name '{new_n}' to unnamed WP #{i + 1}."))
            elif opts.fix_forbidden_names and is_forbidden_numbered_waypoint(cur_u) and cur_u not in name_map:
                new_n = _unique_name(cur_u, used_names, prefix=rename_prefix)
                wp.name = new_n
                name_map[cur_u] = new_n
                changes.append(
                    ProposedChange(
                        new_n,
                        "RENAMED",
                        f"Renamed numbered waypoint '{orig_name}' -> '{new_n}' (removed forbidden initial '{cur_u[0]}').",
                    )
                )
            else:
                used_names.add(cur_u)

            cur_after = (wp.name or "").strip().upper()
            keep_exact = uname in preserve_exact or cur_after in preserve_exact
            if not keep_exact and opts.rounding_mode != "none":
                rlat = _round_coord(wp.lat, opts.rounding_mode)
                rlon = _round_coord(wp.lon, opts.rounding_mode)
                if abs(rlat - wp.lat) > 1e-4 or abs(rlon - wp.lon) > 1e-4:
                    fmt_lbl = "DDD MM" if opts.rounding_mode == "whole_min" else "DDD MM.M"
                    changes.append(
                        ProposedChange(
                            wp.display_name,
                            "ROUNDED",
                            f"Rounded ({wp.lat:.4f}, {wp.lon:.4f}) -> ({rlat:.4f}, {rlon:.4f}) [{fmt_lbl}].",
                        )
                    )
                    wp.lat = rlat
                    wp.lon = rlon
        else:
            used_names.add(wp.name.upper())

    # 3. Optional lateral airspace detours around user-selected zones
    detour_changed = False
    avoid_tokens = [tok.strip().lower() for tok in opts.avoid_airspace_names if tok and tok.strip()]
    if avoid_tokens:
        seen_z: set[Tuple[str, str, str]] = set()
        candidate_zones: List[AirspaceZone] = []
        for z in list(report.intersected_airspaces) + list(report.nearby_airspaces):
            key = (z.name, z.airspace_type, z.source)
            if key in seen_z or z.geometry is None or z.geometry.is_empty:
                continue
            zlow = z.name.lower()
            if any(tok in zlow for tok in avoid_tokens):
                seen_z.add(key)
                candidate_zones.append(z)

        if candidate_zones:
            det_wps: List[Waypoint] = []
            det_seq = 1
            for i in range(len(wps) - 1):
                a, b = wps[i], wps[i + 1]
                det_wps.append(a)
                alts = [v for v in (a.effective_alt_ft, b.effective_alt_ft) if v is not None]
                leg_lo = min(alts) if alts else None
                leg_hi = max(alts) if alts else None
                leg_zones = [
                    z for z in candidate_zones
                    if z.overlaps_altitude(leg_lo, leg_hi, buffer_ft=cfg.airspace_alt_buffer_ft)
                ]
                if not leg_zones:
                    continue
                det_pts, skip_reason = _compute_lateral_detour(
                    a, b, leg_zones, opts.airspace_detour_buffer_nm, br
                )
                if skip_reason:
                    changes.append(
                        ProposedChange(
                            f"{a.display_name}->{b.display_name}",
                            "DETOUR_SKIPPED",
                            skip_reason,
                        )
                    )
                    continue
                if det_pts:
                    obs_union = unary_union([z.geometry for z in leg_zones])
                    if not obs_union.is_valid:
                        obs_union = obs_union.buffer(0)
                    rounded_candidates = [
                        (_round_coord(la, opts.rounding_mode), _round_coord(lo, opts.rounding_mode))
                        for la, lo, _ in det_pts
                    ]
                    if opts.rounding_mode != "none" and _detour_waypoints_clear(
                        a, b, [(lo, la) for la, lo in rounded_candidates], obs_union
                    ):
                        final_coords = rounded_candidates
                    else:
                        final_coords = [(la, lo) for la, lo, _ in det_pts]

                    detour_changed = True
                    alt_m = b.effective_alt_m if b.effective_alt_m is not None else a.effective_alt_m
                    spd_ms = b.speed_ms if b.speed_ms is not None else a.speed_ms
                    for (dlat, dlon), (_, _, note) in zip(final_coords, det_pts):
                        wp_n = _unique_name(f"D{det_seq:02d}", used_names, prefix="D")
                        det_seq += 1
                        det_wps.append(
                            Waypoint(
                                index=0,
                                name=wp_n,
                                lat=dlat,
                                lon=dlon,
                                alt_m=alt_m,
                                alt_kft=(alt_m * 3.28084 / 1000.0) if alt_m is not None else None,
                                speed_ms=spd_ms,
                                speed_kts=(spd_ms * 1.94384449246) if spd_ms is not None else None,
                                turn_type="Flyby",
                                comments=note,
                                raw_extra={"proposed_status": "INSERTED"},
                            )
                        )
                        changes.append(
                            ProposedChange(
                                wp_n,
                                "INSERTED_DETOUR",
                                f"Inserted {wp_n} at ({dlat:.4f}, {dlon:.4f}): {note}.",
                            )
                        )
            det_wps.append(wps[-1])
            wps = det_wps

    # 4. Handle FIR crossings ("snap_published", "insert", or "none")
    if opts.fir_mode != "none":
        fir_crossings = report.fir_crossings
        if detour_changed and report.checked_firs:
            tmp_wps = [copy.deepcopy(w) for w in wps]
            for idx_w, tw in enumerate(tmp_wps):
                tw.index = idx_w
                tw.wp_number = idx_w + 1
            tmp_plan = FlightPlan(
                name=plan.name,
                source_path=plan.source_path,
                source_format=plan.source_format,
                waypoints=tmp_wps,
                campaign=plan.campaign,
                platform_name=plan.platform_name,
            )
            compute_legs(tmp_plan, bridge=br)
            _, fir_crossings, _ = run_fir_check(tmp_plan, cfg, report.checked_firs, br, faacifp=faacifp)

        crossings_by_leg: Dict[int, List[FIRCrossing]] = {}
        for c in fir_crossings:
            if not c.has_named_waypoint:
                crossings_by_leg.setdefault(c.leg_index, []).append(c)

        new_wps: List[Waypoint] = []
        fir_seq = 1
        snap_thresh = opts.fir_snap_max_nm if opts.fir_mode == "snap_published" else cfg.fir_wp_tolerance_nm
        for i in range(len(wps) - 1):
            a = wps[i]
            b = wps[i + 1]
            new_wps.append(a)

            leg_crossings = crossings_by_leg.get(i, [])
            if leg_crossings:
                leg_crossings.sort(key=lambda c: br.spherical_dist_nm(a.lat, a.lon, c.lat, c.lon))
                for c in leg_crossings:
                    if br.spherical_dist_nm(a.lat, a.lon, c.lat, c.lon) < 2.0:
                        continue
                    if br.spherical_dist_nm(b.lat, b.lon, c.lat, c.lon) < 2.0:
                        continue

                    if c.suggested_fix and c.suggested_fix[3] <= snap_thresh:
                        sid, slat, slon, sdist = c.suggested_fix
                        wp_n = sid if sid not in used_names else _unique_name(f"F{fir_seq:02d}", used_names, prefix="F")
                        used_names.add(wp_n)
                        ilat, ilon = slat, slon
                        note = f"Published fix {sid} ({sdist:.1f} NM) at {c.from_fir or 'OUT'}->{c.to_fir or 'OUT'} FIR boundary"
                    else:
                        wp_n = _unique_name(f"F{fir_seq:02d}", used_names, prefix="F")
                        fir_seq += 1
                        ilat = _round_coord(c.lat, opts.rounding_mode)
                        ilon = _round_coord(c.lon, opts.rounding_mode)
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
                    changes.append(
                        ProposedChange(
                            wp_n,
                            "INSERTED_FIR",
                            f"Inserted {wp_n} at ({ilat:.4f}, {ilon:.4f}) for {c.from_fir or 'OUT'}->{c.to_fir or 'OUT'}.",
                        )
                    )

        new_wps.append(wps[-1])
        wps = new_wps

    # 5. Split legs > max_leg_dist_nm (default 450 NM) with intermediate great-circle waypoints
    if opts.split_long_legs:
        max_leg_nm = opts.max_leg_dist_nm or cfg.max_leg_dist_nm
        spaced_wps: List[Waypoint] = []
        mid_seq = 1
        for i in range(len(wps) - 1):
            a, b = wps[i], wps[i + 1]
            spaced_wps.append(a)
            d_nm = br.spherical_dist_nm(a.lat, a.lon, b.lat, b.lon)
            if d_nm > max_leg_nm:
                n_seg = int(math.ceil(d_nm / (max_leg_nm * 0.9)))
                for k in range(1, n_seg):
                    frac = k / n_seg
                    mlat, mlon = _gc_intermediate(a.lat, a.lon, b.lat, b.lon, frac)
                    mlat = _round_coord(mlat, opts.rounding_mode)
                    mlon = _round_coord(mlon, opts.rounding_mode)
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
                    changes.append(
                        ProposedChange(
                            wp_n,
                            "INSERTED_MIDPOINT",
                            f"Inserted {wp_n} at ({mlat:.4f}, {mlon:.4f}) to split {d_nm:.1f} NM leg.",
                        )
                    )
        spaced_wps.append(wps[-1])
        wps = spaced_wps

    # 6. Optional climb/descent buffer fixes (TOC / TOD ~20-30 min from airport)
    if opts.fix_climb_descent_buffers and len(wps) >= 2:
        has_climb_issue = any(f.code in {"CLIMB_BUFFER_TOO_SHORT", "CLIMB_BUFFER_MARGINAL"} for f in report.findings)
        has_descent_issue = any(f.code in {"DESCENT_BUFFER_TOO_SHORT", "DESCENT_BUFFER_MARGINAL"} for f in report.findings)
        max_kts = (platform.max_speed_kts if (platform and platform.max_speed_kts) else 450.0)
        nom_kts = 260.0 if max_kts > 350.0 else 170.0
        nom_ms = nom_kts / 1.94384449246
        target_nm = nom_kts * (max(opts.target_climb_buffer_min, 20.0) / 60.0)

        finite_alts = [w.effective_alt_ft for w in wps if w.effective_alt_ft is not None]
        cruise_ft = max(finite_alts) if finite_alts else 0.0

        if has_climb_issue and cruise_ft > 0.0:
            dep_ft = wps[0].effective_alt_ft or 0.0
            dep_delta = cruise_ft - dep_ft
            if dep_delta >= cfg.climb_cruise_alt_threshold_ft:
                cum_d = 0.0
                toc_seq = 1
                rebuilt: List[Waypoint] = [wps[0]]
                inserted_toc = False
                for i in range(1, len(wps)):
                    prev_w = rebuilt[-1]
                    cur_w = wps[i]
                    leg_d = br.spherical_dist_nm(prev_w.lat, prev_w.lon, cur_w.lat, cur_w.lon)
                    new_cum = cum_d + leg_d
                    if not inserted_toc and i < len(wps) - 1 and new_cum < target_nm:
                        interp_ft = dep_ft + (new_cum / target_nm) * dep_delta
                        cur_ft = cur_w.effective_alt_ft
                        if cur_ft is None or cur_ft > interp_ft:
                            cur_w.alt_kft = interp_ft / 1000.0
                            cur_w.alt_m = interp_ft / 3.28084
                            cur_w.speed_ms = min(cur_w.speed_ms, nom_ms) if cur_w.speed_ms else nom_ms
                            cur_w.speed_kts = cur_w.speed_ms * 1.94384449246
                            changes.append(
                                ProposedChange(
                                    cur_w.display_name,
                                    "ALTITUDE_SNAPPED",
                                    f"Gradual climb profile: set {cur_w.display_name} to {interp_ft:.0f} ft ({new_cum:.1f} NM from dep).",
                                )
                            )
                        rebuilt.append(cur_w)
                        cum_d = new_cum
                    elif not inserted_toc and leg_d > 1.0 and new_cum > target_nm * 1.4 and cum_d < target_nm:
                        frac = max(0.05, min(0.95, (target_nm - cum_d) / leg_d))
                        tlat, tlon = _gc_intermediate(prev_w.lat, prev_w.lon, cur_w.lat, cur_w.lon, frac)
                        tlat = _round_coord(tlat, opts.rounding_mode)
                        tlon = _round_coord(tlon, opts.rounding_mode)
                        wp_n = _unique_name(f"TOC{toc_seq:02d}", used_names, prefix="T")
                        toc_seq += 1
                        toc_alt_ft = cur_w.effective_alt_ft if (cur_w.effective_alt_ft and cur_w.effective_alt_ft >= cruise_ft - 1000.0) else cruise_ft
                        rebuilt.append(
                            Waypoint(
                                index=0,
                                name=wp_n,
                                lat=tlat,
                                lon=tlon,
                                alt_m=toc_alt_ft / 3.28084,
                                alt_kft=toc_alt_ft / 1000.0,
                                speed_ms=nom_ms,
                                speed_kts=nom_kts,
                                turn_type="Flyby",
                                comments=f"Inserted TOC (~{opts.target_climb_buffer_min:.0f} min climb buffer)",
                                raw_extra={"proposed_status": "INSERTED"},
                            )
                        )
                        changes.append(
                            ProposedChange(
                                wp_n,
                                "INSERTED_TOC",
                                f"Inserted {wp_n} at ({tlat:.4f}, {tlon:.4f}), {toc_alt_ft:.0f} ft (~{opts.target_climb_buffer_min:.0f} min after departure).",
                            )
                        )
                        inserted_toc = True
                        rebuilt.append(cur_w)
                        cum_d = new_cum
                    else:
                        if not inserted_toc and i < len(wps) - 1 and cum_d < target_nm:
                            cur_w.speed_ms = min(cur_w.speed_ms, nom_ms) if cur_w.speed_ms else nom_ms
                            cur_w.speed_kts = cur_w.speed_ms * 1.94384449246
                            inserted_toc = True
                        rebuilt.append(cur_w)
                        cum_d = new_cum
                wps = rebuilt

        if has_descent_issue and cruise_ft > 0.0:
            arr_ft = wps[-1].effective_alt_ft or 0.0
            arr_delta = cruise_ft - arr_ft
            if arr_delta >= cfg.climb_cruise_alt_threshold_ft:
                cum_d = 0.0
                tod_seq = 1
                rebuilt_rev: List[Waypoint] = [wps[-1]]
                inserted_tod = False
                for i in range(len(wps) - 2, -1, -1):
                    next_w = rebuilt_rev[-1]
                    cur_w = wps[i]
                    leg_d = br.spherical_dist_nm(cur_w.lat, cur_w.lon, next_w.lat, next_w.lon)
                    new_cum = cum_d + leg_d
                    if not inserted_tod and i > 0 and new_cum < target_nm:
                        interp_ft = arr_ft + (new_cum / target_nm) * arr_delta
                        cur_ft = cur_w.effective_alt_ft
                        if cur_ft is None or cur_ft > interp_ft:
                            cur_w.alt_kft = interp_ft / 1000.0
                            cur_w.alt_m = interp_ft / 3.28084
                            next_w.speed_ms = min(next_w.speed_ms, nom_ms) if next_w.speed_ms else nom_ms
                            next_w.speed_kts = next_w.speed_ms * 1.94384449246
                            changes.append(
                                ProposedChange(
                                    cur_w.display_name,
                                    "ALTITUDE_SNAPPED",
                                    f"Gradual descent profile: set {cur_w.display_name} to {interp_ft:.0f} ft ({new_cum:.1f} NM before arr).",
                                )
                            )
                        rebuilt_rev.append(cur_w)
                        cum_d = new_cum
                    elif not inserted_tod and leg_d > 1.0 and new_cum > target_nm * 1.4 and cum_d < target_nm:
                        frac = max(0.05, min(0.95, (target_nm - cum_d) / leg_d))
                        tlat, tlon = _gc_intermediate(next_w.lat, next_w.lon, cur_w.lat, cur_w.lon, frac)
                        tlat = _round_coord(tlat, opts.rounding_mode)
                        tlon = _round_coord(tlon, opts.rounding_mode)
                        wp_n = _unique_name(f"TOD{tod_seq:02d}", used_names, prefix="T")
                        tod_seq += 1
                        tod_alt_ft = cur_w.effective_alt_ft if (cur_w.effective_alt_ft and cur_w.effective_alt_ft >= cruise_ft - 1000.0) else cruise_ft
                        tod_wp = Waypoint(
                            index=0,
                            name=wp_n,
                            lat=tlat,
                            lon=tlon,
                            alt_m=tod_alt_ft / 3.28084,
                            alt_kft=tod_alt_ft / 1000.0,
                            speed_ms=cur_w.speed_ms,
                            speed_kts=cur_w.speed_kts,
                            turn_type="Flyby",
                            comments=f"Inserted TOD (~{opts.target_climb_buffer_min:.0f} min descent buffer)",
                            raw_extra={"proposed_status": "INSERTED"},
                        )
                        next_w.speed_ms = min(next_w.speed_ms, nom_ms) if next_w.speed_ms else nom_ms
                        next_w.speed_kts = next_w.speed_ms * 1.94384449246
                        rebuilt_rev.append(tod_wp)
                        changes.append(
                            ProposedChange(
                                wp_n,
                                "INSERTED_TOD",
                                f"Inserted {wp_n} at ({tlat:.4f}, {tlon:.4f}), {tod_alt_ft:.0f} ft (~{opts.target_climb_buffer_min:.0f} min before arrival).",
                            )
                        )
                        inserted_tod = True
                        rebuilt_rev.append(cur_w)
                        cum_d = new_cum
                    else:
                        if not inserted_tod and i > 0 and cum_d < target_nm:
                            next_w.speed_ms = min(next_w.speed_ms, nom_ms) if next_w.speed_ms else nom_ms
                            next_w.speed_kts = next_w.speed_ms * 1.94384449246
                            inserted_tod = True
                        rebuilt_rev.append(cur_w)
                        cum_d = new_cum
                wps = list(reversed(rebuilt_rev))

    # 7. Adjust cruise altitudes (Canadian FL290, NAT FL430, and ATC hemispheric odd/even rule)
    if opts.snap_hemispheric_alt is not None:
        use_atc = opts.snap_hemispheric_alt
    elif cfg.force_atc_alt_rule is not None:
        use_atc = cfg.force_atc_alt_rule
    else:
        use_atc = platform.atc_altitude_rule if platform is not None else ((plan.max_alt_ft or 0.0) >= 18000.0)

    # Pre-capture original altitudes so sequential level cruise detection doesn't break when mutating.
    orig_alts: List[Optional[float]] = [w.effective_alt_ft for w in wps]
    plat_max_ft = platform.max_alt_ft if (platform and platform.max_alt_ft) else None
    raised_floor_by_wp: Dict[int, float] = {}

    for i in range(len(wps) - 1):
        a, b = wps[i], wps[i + 1]
        a_ft, b_ft = orig_alts[i], orig_alts[i + 1]
        if a_ft is None or b_ft is None or abs(b_ft - a_ft) > 500.0:
            continue
        d_nm = br.spherical_dist_nm(a.lat, a.lon, b.lat, b.lon)
        if d_nm < 10.0:
            continue

        mid_lat = 0.5 * (a.lat + b.lat)
        mid_lon = 0.5 * (a.lon + b.lon)
        mid_firs = _resolve_firs_for_midpoint(mid_lat, mid_lon, report.checked_firs)
        in_canada = any(c.startswith("CZ") for c in mid_firs)
        in_nat = cfg.nat_ops or any(c in _NAT_OCEANIC_FIRS for c in mid_firs)

        target_ft = b_ft
        reasons: List[str] = []

        if opts.enforce_canadian_fl290 and in_canada and target_ft < cfg.canadian_min_alt_ft - 250.0:
            new_ft = cfg.canadian_min_alt_ft
            if plat_max_ft is not None:
                new_ft = min(new_ft, plat_max_ft)
            if new_ft > target_ft:
                target_ft = new_ft
                reasons.append(f"Canadian FL{int(round(cfg.canadian_min_alt_ft / 100))}")

        if opts.enforce_nat_fl430 and in_nat and target_ft < cfg.nat_min_alt_ft - 250.0:
            new_ft = cfg.nat_min_alt_ft
            if plat_max_ft is not None:
                new_ft = min(new_ft, plat_max_ft)
            if new_ft > target_ft:
                target_ft = new_ft
                reasons.append(f"NAT FL{int(round(cfg.nat_min_alt_ft / 100))}")

        brng = br.bearing_deg(a.lat, a.lon, b.lat, b.lon) % 360.0
        if use_atc and target_ft >= cfg.alt_rule_min_ft:
            if target_ft <= 41000.0:
                snapped = br.atc_snap_alt_ft(target_ft, brng)
            else:
                direction_east = brng < 180.0
                if direction_east:
                    base_k = round((target_ft / 1000.0 - 41.0) / 4.0)
                    snapped = 41000.0 + base_k * 4000.0
                else:
                    base_k = round((target_ft / 1000.0 - 43.0) / 4.0)
                    snapped = 43000.0 + base_k * 4000.0

            # Never drop a Canadian/NAT-raised leg back below its floor
            if opts.enforce_nat_fl430 and in_nat and snapped < cfg.nat_min_alt_ft - 250.0:
                snapped = 45000.0 if (plat_max_ft is None or plat_max_ft >= 45000.0) else cfg.nat_min_alt_ft
            if opts.enforce_canadian_fl290 and in_canada and snapped < cfg.canadian_min_alt_ft - 250.0:
                snapped = cfg.canadian_min_alt_ft + (1000.0 if brng >= 180.0 else 0.0)
            if plat_max_ft is not None and snapped > plat_max_ft:
                snapped = target_ft

            if abs(snapped - target_ft) > cfg.alt_rule_tolerance_ft:
                target_ft = snapped
                reasons.append(f"ATC odd/even for {brng:.0f}°T")

        if reasons:
            # Track minimum floor for both endpoints of a raised leg (skip terminal airports)
            if abs(target_ft - b_ft) > cfg.alt_rule_tolerance_ft:
                if i + 1 < len(wps) - 1:
                    prev_tgt = raised_floor_by_wp.get(i + 1)
                    if prev_tgt is None or target_ft > prev_tgt:
                        raised_floor_by_wp[i + 1] = target_ft
                        b.alt_kft = target_ft / 1000.0
                        b.alt_m = target_ft / 3.28084
                        changes.append(
                            ProposedChange(
                                b.display_name,
                                "ALTITUDE_SNAPPED",
                                f"Adjusted cruise alt {b_ft:.0f} ft -> {target_ft:.0f} ft ({', '.join(reasons)}).",
                            )
                        )
            if any(r.startswith(("Canadian", "NAT")) for r in reasons) and i > 0:
                prev_tgt = raised_floor_by_wp.get(i)
                if prev_tgt is None or target_ft > prev_tgt:
                    raised_floor_by_wp[i] = target_ft
                    cur_a = a.effective_alt_ft or 0.0
                    if target_ft > cur_a + cfg.alt_rule_tolerance_ft:
                        a.alt_kft = target_ft / 1000.0
                        a.alt_m = target_ft / 3.28084
                        changes.append(
                            ProposedChange(
                                a.display_name,
                                "ALTITUDE_SNAPPED",
                                f"Raised cruise leg entry {cur_a:.0f} ft -> {target_ft:.0f} ft ({', '.join(reasons)}).",
                            )
                        )

    # 8. Re-index and recalculate realistic timing, distances, bearings, speeds, and optional curfew shift
    for idx, w in enumerate(wps):
        w.index = idx
        w.wp_number = idx + 1

    start_utc = wps[0].utc_hours if wps[0].utc_hours is not None else 12.0
    utc_off = plan.utc_offset_hours
    if utc_off is None and wps[0].local_hours is not None and wps[0].utc_hours is not None:
        utc_off = wps[0].local_hours - wps[0].utc_hours

    if opts.shift_takeoff_for_curfew:
        local_dep = wps[0].local_hours if wps[0].local_hours is not None else (
            (start_utc + utc_off) if utc_off is not None else None
        )
        if local_dep is not None:
            tod = local_dep % 24.0
            if tod < cfg.earliest_takeoff_local_hour:
                shift_hr = cfg.earliest_takeoff_local_hour - tod
                start_utc += shift_hr
                changes.append(
                    ProposedChange(
                        wps[0].display_name,
                        "RETIMED",
                        f"Shifted takeoff +{shift_hr:.2f} hr to meet {cfg.earliest_takeoff_local_hour:02.0f}:00 local curfew.",
                    )
                )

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
        utc_offset_hours=utc_off,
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
