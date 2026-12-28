"""Shared geometry and altitude-parsing utilities for airspace/FIR checks."""

from __future__ import annotations

import math
import re
from typing import List, Optional, Tuple

from shapely.geometry import LineString, MultiLineString, Polygon
from shapely.ops import unary_union


def parse_altitude_limit(raw: str, unit_hint: str = "") -> Tuple[Optional[float], str]:
    """Parse aviation altitude strings into (altitude_ft_or_None, ref).

    Handles formats such as ``GND``, ``SFC``, ``UNLTD``, ``UNL``, ``FL180``,
    ``10000 FT AMSL``, ``20000M`` (ARINC 424 MSL), ``A02499``, ``02500 AGL``, etc.
    Returns ``(None, 'GND'/'UNL'/'UNK')`` when unbounded or unparseable.
    """
    if not raw:
        return None, "UNK"
    s = raw.strip().upper()
    uh = (unit_hint or "").strip().upper()
    if s in {"GND", "SFC", "SURFACE", "0", "00000", "GROUND"}:
        return 0.0, "GND"
    if s in {"UNLTD", "UNL", "UNLIMITED", "NOTAM", "BY NOTAM", "SEE NOTAM"}:
        return None, "UNL"

    # ARINC 424 flight level: FL180, F180
    m_fl = re.match(r"^F(?:L)?\s*(\d{1,3})\b", s)
    if m_fl:
        return float(m_fl.group(1)) * 100.0, "FL"

    # ARINC 424 leading A (altitude e.g. A02499 or A00500)
    m_a = re.match(r"^A(\d{4,5})$", s)
    if m_a:
        ref = "AGL" if uh == "A" else "MSL"
        return float(m_a.group(1)), ref

    # General numeric with optional unit (FT, M, FL, AMSL, MSL, AGL)
    m_num = re.match(r"^([+-]?\d+(?:,\d{3})*(?:\.\d+)?)\s*(.*)$", s)
    if m_num:
        num = float(m_num.group(1).replace(",", ""))
        rest = (m_num.group(2) + " " + uh).strip()
        if "FL" in rest and num < 1000:
            return num * 100.0, "FL"
        if re.search(r"\b(?:M|METERS|METRES)\b", rest) and "AMSL" not in rest and "MSL" not in rest:
            # Be careful: ARINC 424 single trailing 'M' means MSL in feet, NOT meters!
            return num, "MSL"
        if "AGL" in rest or uh == "A":
            return num, "AGL"
        return num, "MSL"

    return None, "UNK"


def make_circle_polygon(center_lat: float, center_lon: float, radius_nm: float, num_points: int = 48) -> Polygon:
    """Create a geodesic-approximated circle Polygon in (lon, lat) degrees."""
    r_km = radius_nm * 1.852
    earth_r_km = 6371.0088
    ang_dist = r_km / earth_r_km
    lat1 = math.radians(center_lat)
    lon1 = math.radians(center_lon)
    ring = []
    for i in range(num_points):
        brng = 2.0 * math.pi * i / num_points
        lat2 = math.asin(
            math.sin(lat1) * math.cos(ang_dist)
            + math.cos(lat1) * math.sin(ang_dist) * math.cos(brng)
        )
        lon2 = lon1 + math.atan2(
            math.sin(brng) * math.sin(ang_dist) * math.cos(lat1),
            math.cos(ang_dist) - math.sin(lat1) * math.sin(lat2),
        )
        ring.append((math.degrees(lon2), math.degrees(lat2)))
    ring.append(ring[0])
    poly = Polygon(ring)
    return poly if poly.is_valid else poly.buffer(0)


def make_arc_points(
    center_lat: float,
    center_lon: float,
    radius_nm: float,
    start_lat: float,
    start_lon: float,
    end_lat: float,
    end_lon: float,
    clockwise: bool = True,
    step_deg: float = 5.0,
) -> List[Tuple[float, float]]:
    """Interpolate points along an arc from start to end around a center."""

    def _bearing(la1, lo1, la2, lo2):
        p1, p2 = math.radians(la1), math.radians(la2)
        dl = math.radians(lo2 - lo1)
        x = math.sin(dl) * math.cos(p2)
        y = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
        return (math.degrees(math.atan2(x, y)) + 360.0) % 360.0

    b_start = _bearing(center_lat, center_lon, start_lat, start_lon)
    b_end = _bearing(center_lat, center_lon, end_lat, end_lon)
    if clockwise:
        sweep = (b_end - b_start) % 360.0
        if sweep < 1e-6:
            sweep = 360.0
        n_steps = max(2, int(math.ceil(sweep / step_deg)))
        angles = [(b_start + sweep * i / n_steps) % 360.0 for i in range(n_steps + 1)]
    else:
        sweep = (b_start - b_end) % 360.0
        if sweep < 1e-6:
            sweep = 360.0
        n_steps = max(2, int(math.ceil(sweep / step_deg)))
        angles = [(b_start - sweep * i / n_steps) % 360.0 for i in range(n_steps + 1)]

    r_km = radius_nm * 1.852
    ang_dist = r_km / 6371.0088
    lat1 = math.radians(center_lat)
    lon1 = math.radians(center_lon)
    pts: List[Tuple[float, float]] = []
    for ang in angles:
        br = math.radians(ang)
        lat2 = math.asin(
            math.sin(lat1) * math.cos(ang_dist)
            + math.cos(lat1) * math.sin(ang_dist) * math.cos(br)
        )
        lon2 = lon1 + math.atan2(
            math.sin(br) * math.sin(ang_dist) * math.cos(lat1),
            math.cos(ang_dist) - math.sin(lat1) * math.sin(lat2),
        )
        pts.append((math.degrees(lon2), math.degrees(lat2)))
    return pts


def split_antimeridian_line(lon1: float, lat1: float, lon2: float, lat2: float):
    """Split a segment crossing the +/-180° dateline into planar Shapely LineString(s)."""
    if abs(lon2 - lon1) <= 180.0:
        return LineString([(lon1, lat1), (lon2, lat2)])
    # Wrap to compute intersection latitude at ±180°
    if lon1 > 0 and lon2 < 0:
        dx1 = 180.0 - lon1
        dx_total = (lon2 + 360.0) - lon1
        frac = dx1 / dx_total if dx_total else 0.5
        lat_mid = lat1 + frac * (lat2 - lat1)
        return MultiLineString([[(lon1, lat1), (180.0, lat_mid)], [(-180.0, lat_mid), (lon2, lat2)]])
    dx1 = lon1 + 180.0
    dx_total = lon1 - (lon2 - 360.0)
    frac = dx1 / dx_total if dx_total else 0.5
    lat_mid = lat1 + frac * (lat2 - lat1)
    return MultiLineString([[(lon1, lat1), (-180.0, lat_mid)], [(180.0, lat_mid), (lon2, lat2)]])


def leg_linestring_lonlat(lat1: float, lon1: float, lat2: float, lon2: float):
    """Return an antimeridian-safe Shapely LineString/MultiLineString for a leg."""
    return split_antimeridian_line(lon1, lat1, lon2, lat2)


def nm_to_deg_approx(nm: float, lat_deg: float = 0.0) -> float:
    """Roughly convert nautical miles to degrees for Shapely planar buffering."""
    km = nm * 1.852
    cos_lat = max(0.2, math.cos(math.radians(lat_deg)))
    return km / (111.32 * cos_lat)


def normalize_polygon_antimeridian(coords: List[Tuple[float, float]]):
    """Ensure a ring crossing +/-180° is valid for planar queries (clip/shift safely)."""
    if len(coords) < 3:
        return None
    if coords[0] != coords[-1]:
        coords = list(coords) + [coords[0]]
    if len(coords) < 4:
        return None

    # Detect large longitude jumps indicating dateline wrap
    lons = [c[0] for c in coords]
    crosses = any(abs(lons[i + 1] - lons[i]) > 180.0 for i in range(len(lons) - 1))
    if not crosses:
        p = Polygon(coords)
        return p if p.is_valid else p.buffer(0)

    # Shift negative longitudes by +360, build polygon, then intersect with [-180,180] and [180,540].
    shifted = [(lon + 360.0 if lon < 0 else lon, lat) for lon, lat in coords]
    ps = Polygon(shifted)
    if not ps.is_valid:
        ps = ps.buffer(0)
    from shapely.geometry import box

    parts = []
    west = ps.intersection(box(0.0, -90.0, 180.0, 90.0))
    if not west.is_empty:
        parts.append(west)
    east = ps.intersection(box(180.0, -90.0, 360.0, 90.0))
    if not east.is_empty:
        from shapely.affinity import translate

        parts.append(translate(east, xoff=-360.0))
    if not parts:
        return None
    merged = unary_union(parts)
    return merged if merged.is_valid else merged.buffer(0)
