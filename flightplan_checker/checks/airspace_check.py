"""Altitude-aware airspace intersection checker (Restricted, Warning, Prohibited, Alert, MOA, CYR/CYD)."""

from __future__ import annotations

from typing import List, Set, Tuple

from shapely.geometry import box
from shapely.strtree import STRtree

from ..airspace.geometry_utils import leg_linestring_lonlat, nm_to_deg_approx
from ..models import AirspaceZone, CheckConfig, Finding, FlightPlan, Severity


_TYPE_LABELS = {
    "R": "Restricted",
    "W": "Warning",
    "P": "Prohibited",
    "A": "Alert",
    "M": "MOA",
    "U": "Special/NSA",
    "D": "Danger",
    "CYR": "Canadian Restricted",
    "CYD": "Canadian Danger",
    "CYA": "Canadian Advisory",
    "CUSTOM": "Custom Airspace",
}


def _zone_severity(zone: AirspaceZone) -> Severity:
    t = zone.airspace_type.upper()
    if t in {"R", "P", "W", "WARNING", "RESTRICTED", "PROHIBITED", "CYR", "CYD", "D"}:
        return Severity.ERROR
    if t in {"A", "M", "U", "CUSTOM", "SUA"}:
        return Severity.WARNING
    return Severity.INFO


def run_airspace_check(
    plan: FlightPlan,
    config: CheckConfig,
    airspaces: List[AirspaceZone],
) -> Tuple[List[Finding], List[AirspaceZone], List[AirspaceZone]]:
    """Check every flight leg against Restricted/Warning/SUA polygons with altitude filtering."""
    findings: List[Finding] = []
    intersected: List[AirspaceZone] = []
    if not airspaces or not plan.legs:
        return findings, intersected, []

    tree = STRtree([z.geometry for z in airspaces])

    # Collect nearby zones for map visualization context
    lons = [w.lon for w in plan.waypoints]
    lats = [w.lat for w in plan.waypoints]
    context_box = box(min(lons) - 0.75, min(lats) - 0.75, max(lons) + 0.75, max(lats) + 0.75)
    nearby = [
        airspaces[int(i)]
        for i in tree.query(context_box)
        if airspaces[int(i)].geometry.intersects(context_box)
    ]

    seen_intersected: Set[int] = set()
    reported_pairs: Set[Tuple[int, int]] = set()

    for leg in plan.legs:
        ls = leg_linestring_lonlat(leg.start.lat, leg.start.lon, leg.end.lat, leg.end.lon)
        mid_lat = 0.5 * (leg.start.lat + leg.end.lat)
        query_geom = ls
        if config.airspace_lateral_buffer_nm > 0.0:
            buf_deg = nm_to_deg_approx(config.airspace_lateral_buffer_nm, mid_lat)
            query_geom = ls.buffer(buf_deg)

        for idx_np in tree.query(query_geom):
            idx = int(idx_np)
            zone = airspaces[idx]
            atype = zone.airspace_type.upper()

            if not config.include_moa_alert and atype in {"M", "A", "U", "CYA"}:
                continue

            if not zone.geometry.intersects(query_geom):
                continue

            # Altitude-aware filtering: skip if flight band doesn't overlap airspace floor/ceiling.
            if not zone.overlaps_altitude(leg.alt_min_ft, leg.alt_max_ft, buffer_ft=config.airspace_alt_buffer_ft):
                continue

            if (leg.index, idx) in reported_pairs:
                continue
            reported_pairs.add((leg.index, idx))

            if idx not in seen_intersected:
                seen_intersected.add(idx)
                intersected.append(zone)

            # Find representative intersection coordinate
            try:
                inter = ls.intersection(zone.geometry)
                if inter.is_empty:
                    inter = query_geom.intersection(zone.geometry)
                rep_pt = inter.representative_point()
                ilat, ilon = rep_pt.y, rep_pt.x
            except Exception:
                ilat, ilon = mid_lat, 0.5 * (leg.start.lon + leg.end.lon)

            sev = _zone_severity(zone)
            label = _TYPE_LABELS.get(atype, atype)
            alt_desc = (
                f"{int(round(leg.alt_min_ft))}–{int(round(leg.alt_max_ft))} ft"
                if leg.alt_min_ft is not None and leg.alt_max_ft is not None
                else "unknown alt"
            )
            status_tag = f" [{zone.status}]" if zone.status and zone.status != "PUBLISHED" else ""
            agency_note = f" Controlling agency: {zone.controlling_agency}." if zone.controlling_agency else ""

            findings.append(
                Finding(
                    check_id="airspace",
                    severity=sev,
                    code=f"AIRSPACE_{atype}_INTERSECT",
                    message=(
                        f"Leg {leg.index + 1} ({leg.start.display_name} → {leg.end.display_name}, {alt_desc}) "
                        f"intersects {label} airspace '{zone.name}'{status_tag} ({zone.altitude_summary()}) "
                        f"[source: {zone.source}]."
                    ),
                    leg_index=leg.index,
                    lat=ilat,
                    lon=ilon,
                    alt_ft=leg.alt_max_ft,
                    recommendation=(
                        f"Reroute around {zone.name}, adjust altitude outside {zone.altitude_summary()}, "
                        f"or obtain prior ATC/using-agency clearance.{agency_note}"
                    ),
                    details={
                        "airspace_name": zone.name,
                        "airspace_type": atype,
                        "airspace_altitude": zone.altitude_summary(),
                        "status": zone.status,
                        "source": zone.source,
                        "controlling_agency": zone.controlling_agency,
                    },
                )
            )

    # Cap nearby polygons for HTML map rendering performance while preserving all intersected zones
    if len(nearby) > 250:
        intersected_ids = {id(z) for z in intersected}
        priority = [z for z in nearby if id(z) in intersected_ids or z.is_hard_hazard or z.is_warning_or_danger]
        others = [z for z in nearby if id(z) not in {id(p) for p in priority}]
        nearby = priority + others[: max(0, 250 - len(priority))]

    return findings, intersected, nearby
