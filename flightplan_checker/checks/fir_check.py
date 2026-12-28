"""FIR boundary intersection check and named-waypoint verification."""

from __future__ import annotations

import re
from typing import List, Optional, Tuple

from shapely.geometry import Point
from shapely.strtree import STRtree

from ..airspace.faacifp import FAACIFPDatabase
from ..airspace.geometry_utils import leg_linestring_lonlat
from ..models import CheckConfig, FIRCrossing, FIRZone, Finding, FlightPlan, Severity
from ..movinglines_bridge import MovingLinesBridge


_GENERIC_NAME_RE = re.compile(r"^(?:WP|WPT|P|PT|FIX|TP)?\d+$", re.IGNORECASE)
_ML_AUTO_NAME_RE = re.compile(r"^[A-Z]\d{4}$")  # moving_lines default e.g. P1501


def is_meaningful_named_waypoint(name: str) -> bool:
    """Return True if a waypoint name looks like an intentional named fix rather than blank/generic."""
    if not name:
        return False
    s = name.strip().upper()
    if not s:
        return False
    if _GENERIC_NAME_RE.match(s):
        return False
    if _ML_AUTO_NAME_RE.match(s):
        return False
    return True


def _extract_points(geom) -> List[Point]:
    if geom.is_empty:
        return []
    gtype = geom.geom_type
    if gtype == "Point":
        return [geom]
    if gtype == "MultiPoint":
        return list(geom.geoms)
    if gtype in {"LineString", "LinearRing"}:
        coords = list(geom.coords)
        return [Point(coords[0])] if coords else []
    if gtype in {"MultiLineString", "GeometryCollection"}:
        pts: List[Point] = []
        for g in geom.geoms:
            pts.extend(_extract_points(g))
        return pts
    return []


def _fir_at_point(lon: float, lat: float, firs: List[FIRZone], tree: STRtree) -> Optional[FIRZone]:
    pt = Point(lon, lat)
    for idx in tree.query(pt):
        if firs[int(idx)].geometry.contains(pt):
            return firs[int(idx)]
    return None


def _point_frac_along(lat: float, lon: float, start_lat: float, start_lon: float, end_lat: float, end_lon: float) -> float:
    dx = end_lon - start_lon
    dy = end_lat - start_lat
    denom = dx * dx + dy * dy
    if denom < 1e-12:
        return 0.0
    return ((lon - start_lon) * dx + (lat - start_lat) * dy) / denom


def run_fir_check(
    plan: FlightPlan,
    config: CheckConfig,
    firs: List[FIRZone],
    bridge: MovingLinesBridge,
    faacifp: Optional[FAACIFPDatabase] = None,
) -> Tuple[List[Finding], List[FIRCrossing], List[FIRZone]]:
    """Check all flight legs for FIR entries/exits and named waypoint compliance."""
    findings: List[Finding] = []
    crossings: List[FIRCrossing] = []
    if not firs or not plan.legs:
        return findings, crossings, []

    tree = STRtree([f.geometry for f in firs])

    # Determine route bounding box for HTML map context
    from shapely.geometry import box

    lons = [w.lon for w in plan.waypoints]
    lats = [w.lat for w in plan.waypoints]
    route_box = box(min(lons) - 2.0, min(lats) - 2.0, max(lons) + 2.0, max(lats) + 2.0)
    checked_firs = [firs[int(i)] for i in tree.query(route_box) if firs[int(i)].geometry.intersects(route_box)]

    raw_hits: List[Tuple[int, float, float, float, Optional[str], Optional[str], str]] = []
    # Each tuple: (leg_idx, frac, lat, lon, from_fir_code, to_fir_code, direction)

    for leg in plan.legs:
        ls = leg_linestring_lonlat(leg.start.lat, leg.start.lon, leg.end.lat, leg.end.lon)
        cand_idxs = [int(i) for i in tree.query(ls)]
        # Sample points along boundary intersections
        events: List[Tuple[float, float, float, str]] = []
        for idx in cand_idxs:
            fz = firs[idx]
            try:
                inter = ls.intersection(fz.geometry.boundary)
            except Exception:
                continue
            for pt in _extract_points(inter):
                frac = _point_frac_along(pt.y, pt.x, leg.start.lat, leg.start.lon, leg.end.lat, leg.end.lon)
                events.append((frac, pt.y, pt.x, fz.code))

        # Sort events along the leg and cluster hits within 1.5 NM of each other (shared border).
        events.sort(key=lambda e: e[0])
        clusters: List[List[Tuple[float, float, float, str]]] = []
        for ev in events:
            if not clusters:
                clusters.append([ev])
                continue
            prev = clusters[-1][0]
            if bridge.spherical_dist_nm(prev[1], prev[2], ev[1], ev[2]) <= 1.5:
                clusters[-1].append(ev)
            else:
                clusters.append([ev])

        for cl in clusters:
            frac = sum(e[0] for e in cl) / len(cl)
            clat = sum(e[1] for e in cl) / len(cl)
            clon = sum(e[2] for e in cl) / len(cl)
            # Determine FIR just before and just after crossing point along leg
            eps = 0.005
            f_before = max(0.0, frac - eps)
            f_after = min(1.0, frac + eps)
            blat = leg.start.lat + f_before * (leg.end.lat - leg.start.lat)
            blon = leg.start.lon + f_before * (leg.end.lon - leg.start.lon)
            alat = leg.start.lat + f_after * (leg.end.lat - leg.start.lat)
            alon = leg.start.lon + f_after * (leg.end.lon - leg.start.lon)

            # Avoid antimeridian interpolation artifact
            if abs(leg.end.lon - leg.start.lon) > 180.0:
                from_z = _fir_at_point(leg.start.lon, leg.start.lat, firs, tree)
                to_z = _fir_at_point(leg.end.lon, leg.end.lat, firs, tree)
            else:
                from_z = _fir_at_point(blon, blat, firs, tree)
                to_z = _fir_at_point(alon, alat, firs, tree)

            from_code = from_z.code if from_z else None
            to_code = to_z.code if to_z else None
            if from_code == to_code:
                # Grazing touch or duplicate polygon edge — check involved codes
                involved = sorted({e[3] for e in cl})
                if len(involved) >= 2:
                    from_code, to_code = involved[0], involved[1]
                else:
                    continue

            if from_code and to_code:
                direction = "CROSS"
            elif to_code and not from_code:
                direction = "ENTER"
            else:
                direction = "EXIT"
            raw_hits.append((leg.index, frac, clat, clon, from_code, to_code, direction))

    # Deduplicate crossings that occur at a shared vertex (end of leg i == start of leg i+1).
    deduped = []
    for hit in raw_hits:
        if deduped:
            prev = deduped[-1]
            if bridge.spherical_dist_nm(prev[2], prev[3], hit[2], hit[3]) <= 1.5 and prev[4] == hit[4] and prev[5] == hit[5]:
                continue
        deduped.append(hit)

    for leg_idx, _frac, clat, clon, from_code, to_code, direction in deduped:
        # Find nearest waypoint on the flight plan
        best_wp = None
        best_dist = float("inf")
        for wp in plan.waypoints:
            d = bridge.spherical_dist_nm(clat, clon, wp.lat, wp.lon)
            if d < best_dist:
                best_dist = d
                best_wp = wp

        within_tol = best_wp is not None and best_dist <= config.fir_wp_tolerance_nm
        has_named = bool(within_tol and best_wp is not None and is_meaningful_named_waypoint(best_wp.name))

        is_pub: Optional[bool] = None
        suggested: Optional[Tuple[str, float, float, float]] = None

        if faacifp is not None and config.check_published_fixes:
            if has_named and best_wp is not None:
                is_pub = faacifp.is_published_fix(best_wp.name, near_lat=clat, near_lon=clon, max_dist_nm=15.0)
                if not is_pub:
                    # Only flag if this area actually has FAACIFP18 coverage
                    near_any = faacifp.nearest_fix(clat, clon, max_dist_nm=60.0)
                    if near_any is not None:
                        fx, dist_nm = near_any
                        suggested = (fx.ident, fx.lat, fx.lon, dist_nm)
                    else:
                        is_pub = None  # outside FAA CIFP coverage
            else:
                near_any = faacifp.nearest_fix(clat, clon, max_dist_nm=40.0)
                if near_any is not None:
                    fx, dist_nm = near_any
                    suggested = (fx.ident, fx.lat, fx.lon, dist_nm)

        crossing = FIRCrossing(
            leg_index=leg_idx,
            lat=clat,
            lon=clon,
            from_fir=from_code,
            to_fir=to_code,
            direction=direction,
            nearest_wp_index=best_wp.index if best_wp is not None else None,
            nearest_wp_name=best_wp.display_name if best_wp is not None else "",
            nearest_wp_dist_nm=round(best_dist, 2) if best_wp is not None else None,
            has_named_waypoint=has_named,
            is_published_fix=is_pub,
            suggested_fix=suggested,
        )
        crossings.append(crossing)

        def _fmt_dm(deg: float, is_lat: bool) -> str:
            hem = ("N" if deg >= 0 else "S") if is_lat else ("E" if deg >= 0 else "W")
            a = abs(deg)
            d = int(a)
            m = (a - d) * 60.0
            w = 2 if is_lat else 3
            return f"{hem}{d:0{w}d} {m:04.1f}"

        def _paste_str(ident: str, la: float, lo: float) -> str:
            return (
                f"Paste into Excel -> Lat: {la:.4f}, Lon: {lo:.4f}, WP: {ident} "
                f"({_fmt_dm(la, True)}, {_fmt_dm(lo, False)})"
            )

        pair_desc = f"{from_code or 'OUTSIDE'} → {to_code or 'OUTSIDE'}"
        if not within_tol:
            if suggested:
                sid, slat, slon, sdist = suggested
                rec = (
                    f"Insert published FAACIFP18 fix {sid} ({sdist:.1f} NM from FIR boundary). "
                    + _paste_str(sid, slat, slon)
                )
            else:
                rec = (
                    f"Insert a named waypoint within {config.fir_wp_tolerance_nm:.1f} NM of FIR boundary. "
                    + _paste_str("<5-CHAR-FIX>", clat, clon)
                )
            findings.append(
                Finding(
                    check_id="fir",
                    severity=Severity.WARNING,
                    code="FIR_MISSING_WAYPOINT",
                    message=(
                        f"Leg {leg_idx + 1} crosses FIR boundary ({pair_desc}) without a waypoint "
                        f"(nearest is {best_wp.display_name if best_wp else 'none'} at {best_dist:.1f} NM)."
                    ),
                    leg_index=leg_idx,
                    wp_index=best_wp.index if best_wp is not None else None,
                    lat=clat,
                    lon=clon,
                    recommendation=rec,
                    details={"from_fir": from_code, "to_fir": to_code, "nearest_wp_dist_nm": round(best_dist, 2)},
                )
            )
        elif not has_named:
            if suggested:
                sid, slat, slon, sdist = suggested
                rec = (
                    f"Rename waypoint {best_wp.display_name} to published fix {sid} ({sdist:.1f} NM away). "
                    + _paste_str(sid, slat, slon)
                )
            else:
                rec = (
                    f"Rename waypoint {best_wp.display_name} to an approved named/published FIR-crossing fix. "
                    + _paste_str("<5-CHAR-FIX>", best_wp.lat if best_wp else clat, best_wp.lon if best_wp else clon)
                )
            findings.append(
                Finding(
                    check_id="fir",
                    severity=Severity.WARNING,
                    code="FIR_UNNAMED_WAYPOINT",
                    message=(
                        f"FIR boundary crossing ({pair_desc}) on leg {leg_idx + 1} uses blank or generic "
                        f"waypoint '{best_wp.display_name}' ({best_dist:.1f} NM from boundary)."
                    ),
                    leg_index=leg_idx,
                    wp_index=best_wp.index if best_wp is not None else None,
                    lat=clat,
                    lon=clon,
                    recommendation=rec,
                    details={"from_fir": from_code, "to_fir": to_code, "wp_name": best_wp.name},
                )
            )
        elif is_pub is False:
            rec = f"Verify '{best_wp.name}' is an approved ICAO/ATC reporting point."
            if suggested:
                sid, slat, slon, sdist = suggested
                rec += f" Nearest published FAACIFP18 fix: {sid} ({sdist:.1f} NM away). " + _paste_str(sid, slat, slon)
            findings.append(
                Finding(
                    check_id="fir",
                    severity=Severity.WARNING,
                    code="FIR_UNPUBLISHED_FIX",
                    message=(
                        f"FIR crossing ({pair_desc}) waypoint '{best_wp.name}' was not found as a published "
                        f"fix/navaid in FAACIFP18 near {clat:.4f}, {clon:.4f}."
                    ),
                    leg_index=leg_idx,
                    wp_index=best_wp.index if best_wp is not None else None,
                    lat=clat,
                    lon=clon,
                    recommendation=rec,
                    details={"from_fir": from_code, "to_fir": to_code, "wp_name": best_wp.name},
                )
            )
        else:
            pub_note = " (verified in FAACIFP18)" if is_pub else ""
            findings.append(
                Finding(
                    check_id="fir",
                    severity=Severity.INFO,
                    code="FIR_CROSSING_OK",
                    message=(
                        f"FIR boundary crossing ({pair_desc}) uses named waypoint '{best_wp.name}' "
                        f"({best_dist:.1f} NM from boundary){pub_note}."
                    ),
                    leg_index=leg_idx,
                    wp_index=best_wp.index if best_wp is not None else None,
                    lat=clat,
                    lon=clon,
                    details={"from_fir": from_code, "to_fir": to_code, "wp_name": best_wp.name},
                )
            )

    return findings, crossings, checked_firs
