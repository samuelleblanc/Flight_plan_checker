"""Flight plan loaders (Excel .xlsx/.xlsm and KML/KMZ) and leg computation."""

from __future__ import annotations

from pathlib import Path
from typing import List, Optional

from ..models import FlightLeg, FlightPlan
from ..movinglines_bridge import MovingLinesBridge


def compute_legs(plan: FlightPlan, bridge: Optional[MovingLinesBridge] = None) -> List[FlightLeg]:
    """Compute FlightLeg geometry, bearing, speed, and climb rate using moving_lines math."""
    br = bridge or MovingLinesBridge()
    wps = plan.waypoints
    legs: List[FlightLeg] = []
    for i in range(len(wps) - 1):
        a, b = wps[i], wps[i + 1]
        dist_km = br.spherical_dist_km(a.lat, a.lon, b.lat, b.lon)
        dist_nm = dist_km / 1.852
        bearing = br.bearing_deg(a.lat, a.lon, b.lat, b.lon) if dist_km > 1e-6 else 0.0
        end_bearing = (
            (br.bearing_deg(b.lat, b.lon, a.lat, a.lon) + 180.0) % 360.0
            if dist_km > 1e-6
            else bearing
        )

        # Populate missing distance/bearing on waypoints without overwriting user data.
        if b.dist_km is None:
            b.dist_km = dist_km
        if b.dist_nm is None:
            b.dist_nm = dist_nm
        if a.bearing_deg is None:
            a.bearing_deg = bearing

        alt_start = a.effective_alt_ft
        alt_end = b.effective_alt_ft

        dt_min: Optional[float] = None
        if a.utc_hours is not None and b.utc_hours is not None:
            raw_dt = (b.utc_hours - a.utc_hours) * 60.0
            # Handle midnight rollover only for modest negative jumps? Leave negative
            # jumps intact so physics_check can flag non-monotonic UTC!
            dt_min = raw_dt
        elif b.leg_time_min is not None:
            dt_min = b.leg_time_min

        gs_kts: Optional[float] = None
        if dt_min is not None and dt_min > 0.01:
            gs_kts = dist_nm / (dt_min / 60.0)
        elif b.effective_speed_kts is not None:
            gs_kts = b.effective_speed_kts

        climb_fpm: Optional[float] = None
        if alt_start is not None and alt_end is not None and dt_min is not None and dt_min > 0.01:
            climb_fpm = (alt_end - alt_start) / dt_min

        legs.append(
            FlightLeg(
                index=i,
                start=a,
                end=b,
                dist_km=dist_km,
                dist_nm=dist_nm,
                bearing_deg=bearing,
                end_bearing_deg=end_bearing,
                alt_start_ft=alt_start,
                alt_end_ft=alt_end,
                dt_min=dt_min,
                ground_speed_kts=gs_kts,
                climb_rate_fpm=climb_fpm,
            )
        )
    plan.legs = legs
    return legs


def load_flight_plans(
    path: str | Path,
    sheet: Optional[str] = None,
    bridge: Optional[MovingLinesBridge] = None,
) -> List[FlightPlan]:
    """Load one or more FlightPlan objects from an Excel (.xlsx/.xlsm) or KML/KMZ file."""
    p = Path(path).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(f"Flight plan file not found: {p}")

    suffix = p.suffix.lower()
    if suffix in {".xlsx", ".xlsm"}:
        from .excel_loader import load_excel_flight_plans

        plans = load_excel_flight_plans(p, sheet_name=sheet, bridge=bridge)
    elif suffix in {".kml", ".kmz"}:
        from .kml_loader import load_kml_flight_plans

        plans = load_kml_flight_plans(p, track_name=sheet, bridge=bridge)
    else:
        raise ValueError(
            f"Unsupported flight plan format '{suffix}'. Expected .xlsx, .xlsm, .kml, or .kmz."
        )

    for plan in plans:
        compute_legs(plan, bridge=bridge)
    return plans


__all__ = ["compute_legs", "load_flight_plans"]
