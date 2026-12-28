"""Fast indexed ARINC 424 parser for moving_lines bundled ``FAACIFP18``.

Extracts:
- Enroute Waypoints (``EA``) — ~32k FAA published 5-letter fixes
- VHF Navaids / VORs (``D ``) — ~2k VOR/VORTAC/VOR-DME with magnetic variation
- NDB Navaids (``DB``)
- Airports (``P A``) — lat/lon and field elevation [ft MSL]
- Restrictive Airspace (``UR``) — Restricted (R), Warning (W), Prohibited (P), Alert (A),
  MOA (M), and Special (U) polygons/circles with floor/ceiling altitude limits.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from shapely.geometry import Polygon

from ..models import AirspaceZone
from .geometry_utils import (
    make_arc_points,
    make_circle_polygon,
    normalize_polygon_antimeridian,
    parse_altitude_limit,
)


@dataclass(frozen=True)
class NavFix:
    """Published FAA fix, navaid, or airport from FAACIFP18."""

    ident: str
    lat: float
    lon: float
    fix_type: str  # "FIX", "VOR", "NDB", "AIRPORT"
    elevation_ft: Optional[float] = None
    name: str = ""
    mag_var_deg: Optional[float] = None


def _parse_arinc_lat(s: str) -> Optional[float]:
    if len(s) != 9 or s[0] not in {"N", "S"}:
        return None
    try:
        deg = int(s[1:3]) + int(s[3:5]) / 60.0 + int(s[5:9]) / 360000.0
        return -deg if s[0] == "S" else deg
    except ValueError:
        return None


def _parse_arinc_lon(s: str) -> Optional[float]:
    if len(s) != 10 or s[0] not in {"E", "W"}:
        return None
    try:
        deg = int(s[1:4]) + int(s[4:6]) / 60.0 + int(s[6:10]) / 360000.0
        return -deg if s[0] == "W" else deg
    except ValueError:
        return None


def _parse_arinc_magvar(s: str) -> Optional[float]:
    s = s.strip()
    if len(s) == 5 and s[0] in {"E", "W"}:
        try:
            deg = int(s[1:]) / 10.0
            return -deg if s[0] == "W" else deg
        except ValueError:
            return None
    return None


def _haversine_nm(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return (2.0 * 6371.0088 * math.asin(min(1.0, math.sqrt(a)))) / 1.852


class FAACIFPDatabase:
    """In-memory index of FAA FAACIFP18 fixes, navaids, airports, and SUA polygons."""

    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser().resolve()
        if not self.path.is_file():
            raise FileNotFoundError(f"FAACIFP18 file not found: {self.path}")
        self.fixes: Dict[str, List[NavFix]] = {}
        self.airports: Dict[str, NavFix] = {}
        self.airspaces: List[AirspaceZone] = []
        self.cycle_header: str = ""
        self._loaded_fixes = False
        self._loaded_airspaces = False

    def load_fixes(self) -> None:
        """Index enroute waypoints (EA), VHF navaids (D ), NDBs (DB), and airports (P A)."""
        if self._loaded_fixes:
            return
        with self.path.open("r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if line.startswith("HDR01"):
                    self.cycle_header = line.strip()
                    continue
                if len(line) < 60:
                    continue
                sec = line[4]
                sub = line[5]

                # Enroute waypoints (EA)
                if sec == "E" and sub == "A":
                    ident = line[13:18].strip().upper()
                    lat = _parse_arinc_lat(line[32:41])
                    lon = _parse_arinc_lon(line[41:51])
                    if ident and lat is not None and lon is not None:
                        self.fixes.setdefault(ident, []).append(
                            NavFix(ident=ident, lat=lat, lon=lon, fix_type="FIX")
                        )

                # VHF navaids / VORs (D )
                elif sec == "D" and sub == " " and len(line) >= 79:
                    ident = line[13:17].strip().upper()
                    lat = _parse_arinc_lat(line[32:41])
                    lon = _parse_arinc_lon(line[41:51])
                    if lat is None or lon is None:
                        # DME-only records store coordinates at columns 55:74
                        lat = _parse_arinc_lat(line[55:64])
                        lon = _parse_arinc_lon(line[64:74])
                    magvar = _parse_arinc_magvar(line[74:79])
                    if ident and lat is not None and lon is not None:
                        self.fixes.setdefault(ident, []).append(
                            NavFix(ident=ident, lat=lat, lon=lon, fix_type="VOR", mag_var_deg=magvar)
                        )

                # NDB navaids (DB)
                elif sec == "D" and sub == "B":
                    ident = line[13:17].strip().upper()
                    lat = _parse_arinc_lat(line[32:41])
                    lon = _parse_arinc_lon(line[41:51])
                    if ident and lat is not None and lon is not None:
                        self.fixes.setdefault(ident, []).append(
                            NavFix(ident=ident, lat=lat, lon=lon, fix_type="NDB")
                        )

                # Airports (P A)
                elif sec == "P" and len(line) >= 62 and line[12] == "A":
                    icao = line[6:10].strip().upper()
                    lat = _parse_arinc_lat(line[32:41])
                    lon = _parse_arinc_lon(line[41:51])
                    elev_raw = line[56:61].strip()
                    elev_ft: Optional[float] = None
                    if elev_raw:
                        try:
                            elev_ft = float(elev_raw)
                        except ValueError:
                            elev_ft = None
                    ap_name = line[93:123].strip() if len(line) >= 95 else ""
                    if icao and lat is not None and lon is not None:
                        ap = NavFix(
                            ident=icao,
                            lat=lat,
                            lon=lon,
                            fix_type="AIRPORT",
                            elevation_ft=elev_ft,
                            name=ap_name,
                        )
                        self.airports[icao] = ap
                        self.fixes.setdefault(icao, []).append(ap)

        self._loaded_fixes = True

    def load_airspaces(self, include_types: Optional[set[str]] = None) -> List[AirspaceZone]:
        """Parse ARINC 424 Restrictive Airspace (UR) records into Shapely AirspaceZones."""
        if self._loaded_airspaces:
            if include_types is None:
                return self.airspaces
            return [z for z in self.airspaces if z.airspace_type in include_types]

        groups: Dict[Tuple[str, str, str, str], Dict] = {}
        with self.path.open("r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if len(line) < 52 or line[4:6] != "UR":
                    continue
                region = line[6:8].strip()
                rtype = line[8].strip().upper()
                desig = line[9:19].strip()
                mult = line[19].strip()
                seq_str = line[20:24].strip()
                cont = line[24].strip()

                key = (region, rtype, desig, mult)
                grp = groups.setdefault(
                    key,
                    {
                        "rtype": rtype,
                        "desig": desig,
                        "name": "",
                        "lower_raw": "",
                        "lower_unit": "",
                        "upper_raw": "",
                        "upper_unit": "",
                        "agency": "",
                        "records": [],
                    },
                )

                # Continuation 2 holds controlling agency name
                if cont == "2":
                    if len(line) >= 99:
                        grp["agency"] = line[99:123].strip()
                    continue

                if cont in {"0", "1"}:
                    if not grp["lower_raw"] and len(line) >= 87:
                        grp["lower_raw"] = line[81:86].strip()
                        grp["lower_unit"] = line[86].strip()
                        grp["upper_raw"] = line[87:92].strip()
                        grp["upper_unit"] = line[92].strip() if len(line) > 92 else ""
                    if not grp["name"] and len(line) >= 94:
                        grp["name"] = line[93:123].strip()

                try:
                    seq = int(seq_str)
                except ValueError:
                    seq = len(grp["records"]) * 10

                via = line[30:32] if len(line) >= 32 else "G "
                lat = _parse_arinc_lat(line[32:41])
                lon = _parse_arinc_lon(line[41:51])
                arc_lat = _parse_arinc_lat(line[51:60]) if len(line) >= 60 else None
                arc_lon = _parse_arinc_lon(line[60:70]) if len(line) >= 70 else None
                arc_dist_raw = line[70:74].strip() if len(line) >= 74 else ""
                arc_dist_nm = None
                if arc_dist_raw:
                    try:
                        arc_dist_nm = int(arc_dist_raw) / 10.0
                    except ValueError:
                        arc_dist_nm = None

                grp["records"].append(
                    (seq, via, lat, lon, arc_lat, arc_lon, arc_dist_nm)
                )

        zones: List[AirspaceZone] = []
        for (region, rtype, desig, mult), grp in groups.items():
            recs = sorted(grp["records"], key=lambda r: r[0])
            if not recs:
                continue
            geom = self._build_ur_geometry(recs)
            if geom is None or geom.is_empty:
                continue

            lo_ft, lo_ref = parse_altitude_limit(grp["lower_raw"], grp["lower_unit"])
            hi_ft, hi_ref = parse_altitude_limit(grp["upper_raw"], grp["upper_unit"])

            def _fmt_arinc_alt(raw_val: str, ft_val: Optional[float], ref: str) -> str:
                if ref == "GND":
                    return "GND"
                if ref == "UNL":
                    return "UNLTD"
                if ref == "FL" and ft_val is not None:
                    return f"FL{int(round(ft_val / 100.0)):03d}"
                if ft_val is not None:
                    return f"{int(round(ft_val))} ft {ref if ref in {'MSL', 'AGL'} else 'MSL'}"
                return raw_val

            label = grp["name"] or f"{rtype}-{desig}"
            if mult and mult != "A":
                label = f"{label} ({mult})"

            zones.append(
                AirspaceZone(
                    name=label,
                    airspace_type=rtype,
                    geometry=geom,
                    lower_ft=lo_ft,
                    upper_ft=hi_ft,
                    lower_raw=_fmt_arinc_alt(grp["lower_raw"], lo_ft, lo_ref),
                    upper_raw=_fmt_arinc_alt(grp["upper_raw"], hi_ft, hi_ref),
                    lower_ref=lo_ref,
                    upper_ref=hi_ref,
                    status="PUBLISHED",
                    controlling_agency=grp["agency"],
                    source="FAACIFP18",
                    metadata={"region": region, "designation": desig, "multiple_code": mult},
                )
            )

        self.airspaces = zones
        self._loaded_airspaces = True
        if include_types is None:
            return self.airspaces
        return [z for z in self.airspaces if z.airspace_type in include_types]

    @staticmethod
    def _build_ur_geometry(recs: List[Tuple]):
        # Full circle case: single record with 'C' boundary via + origin + radius
        if len(recs) == 1 and recs[0][1].startswith("C"):
            _, _, _, _, c_lat, c_lon, r_nm = recs[0]
            if c_lat is not None and c_lon is not None and r_nm is not None and r_nm > 0:
                return make_circle_polygon(c_lat, c_lon, r_nm)
            return None

        ring: List[Tuple[float, float]] = []
        for idx, (_, via, lat, lon, arc_lat, arc_lon, arc_dist_nm) in enumerate(recs):
            if via.startswith("C") and arc_lat is not None and arc_lon is not None and arc_dist_nm:
                return make_circle_polygon(arc_lat, arc_lon, arc_dist_nm)
            if lat is None or lon is None:
                continue

            if idx > 0 and via[:1] in {"L", "R"} and arc_lat is not None and arc_lon is not None and arc_dist_nm:
                # Arc from current vertex (lat, lon) to next vertex (or first vertex if closing)
                nxt = recs[idx + 1] if idx + 1 < len(recs) else recs[0]
                end_lat, end_lon = nxt[2], nxt[3]
                if end_lat is not None and end_lon is not None:
                    arc_pts = make_arc_points(
                        arc_lat,
                        arc_lon,
                        arc_dist_nm,
                        lat,
                        lon,
                        end_lat,
                        end_lon,
                        clockwise=(via[0] == "R"),
                    )
                    ring.extend(arc_pts)
                    continue

            ring.append((lon, lat))

        if len(ring) < 3:
            return None
        geom = normalize_polygon_antimeridian(ring)
        if geom is None:
            return None
        return geom

    # ---- Query APIs ----

    def is_published_fix(self, ident: str, near_lat: Optional[float] = None, near_lon: Optional[float] = None, max_dist_nm: float = 10.0) -> bool:
        """Return True if ``ident`` matches a real FAACIFP18 fix/navaid/airport."""
        self.load_fixes()
        key = ident.strip().upper()
        matches = self.fixes.get(key)
        if not matches:
            return False
        if near_lat is None or near_lon is None:
            return True
        return any(_haversine_nm(near_lat, near_lon, m.lat, m.lon) <= max_dist_nm for m in matches)

    def lookup_fix(self, ident: str) -> List[NavFix]:
        self.load_fixes()
        return list(self.fixes.get(ident.strip().upper(), []))

    def nearest_fix(
        self,
        lat: float,
        lon: float,
        max_dist_nm: float = 60.0,
        fix_types: Optional[set[str]] = None,
    ) -> Optional[Tuple[NavFix, float]]:
        """Find the nearest published FAACIFP18 fix/navaid to (lat, lon)."""
        self.load_fixes()
        lat_tol = max_dist_nm / 60.0 + 0.1
        lon_tol = lat_tol / max(0.2, math.cos(math.radians(lat)))
        best: Optional[Tuple[NavFix, float]] = None
        for fix_list in self.fixes.values():
            for fx in fix_list:
                if fix_types and fx.fix_type not in fix_types:
                    continue
                if abs(fx.lat - lat) > lat_tol or abs(fx.lon - lon) > lon_tol:
                    continue
                d = _haversine_nm(lat, lon, fx.lat, fx.lon)
                if d <= max_dist_nm and (best is None or d < best[1]):
                    best = (fx, d)
        return best

    def nearest_airport(self, lat: float, lon: float, max_dist_nm: float = 15.0) -> Optional[Tuple[NavFix, float]]:
        """Find the nearest FAACIFP18 airport to (lat, lon)."""
        self.load_fixes()
        best: Optional[Tuple[NavFix, float]] = None
        for ap in self.airports.values():
            if abs(ap.lat - lat) > max_dist_nm / 50.0 + 0.1:
                continue
            d = _haversine_nm(lat, lon, ap.lat, ap.lon)
            if d <= max_dist_nm and (best is None or d < best[1]):
                best = (ap, d)
        return best
