"""Dropsonde release checks: Canada no-drop KMZ line/polygons and Greenland 15 NM coastal buffer."""

from __future__ import annotations

import csv
import json
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, List, Optional, Tuple

from shapely.geometry import LineString, MultiPolygon, Point, Polygon, shape
from shapely.ops import nearest_points

from ..models import CheckConfig, Finding, FlightPlan, Severity, SpecialPoint
from ..movinglines_bridge import MovingLinesBridge


_GREENLAND_GEOJSON = Path(__file__).resolve().parent.parent / "data" / "greenland_coast.geojson"
_NURTURE_KMZ = Path(__file__).resolve().parent.parent / "data" / "NURTURE_27_Dropsonde_Limits.kmz"


def _local_tag(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _load_greenland_geom():
    if not _GREENLAND_GEOJSON.is_file():
        return None
    data = json.loads(_GREENLAND_GEOJSON.read_text(encoding="utf-8"))
    feats = data.get("features", [])
    if not feats:
        return None
    geom = shape(feats[0]["geometry"])
    return geom if geom.is_valid else geom.buffer(0)


def _load_dropsondes_from_file(path: str | Path) -> List[SpecialPoint]:
    p = Path(path).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(f"Dropsonde file not found: {p}")
    suf = p.suffix.lower()
    out: List[SpecialPoint] = []
    if suf == ".csv":
        with p.open("r", encoding="utf-8", errors="ignore") as f:
            reader = csv.DictReader(f)
            for idx, row in enumerate(reader, start=1):
                norm = {k.strip().lower(): v for k, v in row.items() if k}
                lat_v = norm.get("lat") or norm.get("latitude") or norm.get("lat[deg]")
                lon_v = norm.get("lon") or norm.get("longitude") or norm.get("lon[deg]")
                if lat_v is None or lon_v is None:
                    continue
                try:
                    lat, lon = float(lat_v), float(lon_v)
                except ValueError:
                    continue
                lbl = str(norm.get("label") or norm.get("name") or f"DS{idx:02d}").strip()
                out.append(SpecialPoint(label=lbl, sp_type="drop_sonde", lat=lat, lon=lon))
    elif suf in {".kml", ".kmz"}:
        if suf == ".kmz":
            with zipfile.ZipFile(p, "r") as zf:
                kmls = [n for n in zf.namelist() if n.lower().endswith(".kml")]
                raw = zf.read(kmls[0]) if kmls else b""
        else:
            raw = p.read_bytes()
        if raw:
            root = ET.fromstring(raw)
            for pm in root.iter():
                if _local_tag(pm.tag) != "Placemark":
                    continue
                name = ""
                for ch in pm:
                    if _local_tag(ch.tag) == "name" and ch.text:
                        name = ch.text.strip()
                for pt_el in pm.iter():
                    if _local_tag(pt_el.tag) == "Point":
                        for c_el in pt_el.iter():
                            if _local_tag(c_el.tag) == "coordinates" and c_el.text:
                                parts = c_el.text.strip().split()[0].split(",")
                                if len(parts) >= 2:
                                    out.append(
                                        SpecialPoint(
                                            label=name or f"DS{len(out) + 1:02d}",
                                            sp_type="drop_sonde",
                                            lat=float(parts[1]),
                                            lon=float(parts[0]),
                                        )
                                    )
    return out


def _parse_nodrop_kmz(path: str | Path) -> Tuple[List[Tuple[str, LineString]], List[Tuple[str, Polygon]]]:
    """Parse KML/KMZ containing red no-drop LineString(s) and village/zone Polygon(s)."""
    p = Path(path).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(f"Dropsonde no-drop KMZ/KML not found: {p}")
    if p.suffix.lower() == ".kmz":
        with zipfile.ZipFile(p, "r") as zf:
            kmls = [n for n in zf.namelist() if n.lower().endswith(".kml")]
            if not kmls:
                return [], []
            raw = zf.read(kmls[0])
    else:
        raw = p.read_bytes()

    root = ET.fromstring(raw)
    lines: List[Tuple[str, LineString]] = []
    polys: List[Tuple[str, Polygon]] = []

    for pm in root.iter():
        if _local_tag(pm.tag) != "Placemark":
            continue
        name = ""
        for ch in pm:
            if _local_tag(ch.tag) == "name" and ch.text:
                name = ch.text.strip()

        for sub in pm.iter():
            t = _local_tag(sub.tag)
            if t == "LineString":
                for cel in sub.iter():
                    if _local_tag(cel.tag) == "coordinates" and cel.text:
                        pts = []
                        for tok in cel.text.strip().split():
                            parts = tok.split(",")
                            if len(parts) >= 2:
                                pts.append((float(parts[0]), float(parts[1])))
                        if len(pts) >= 4 and pts[0] == pts[-1]:
                            poly = Polygon(pts)
                            if not poly.is_valid:
                                poly = poly.buffer(0)
                            if not poly.is_empty:
                                polys.append((name or "Village Circle", poly))
                        elif len(pts) >= 2:
                            lines.append((name or "Canada No-Drop Line", LineString(pts)))
            elif t == "Polygon":
                for cel in sub.iter():
                    if _local_tag(cel.tag) == "coordinates" and cel.text:
                        pts = []
                        for tok in cel.text.strip().split():
                            parts = tok.split(",")
                            if len(parts) >= 2:
                                pts.append((float(parts[0]), float(parts[1])))
                        if len(pts) >= 3:
                            if pts[0] != pts[-1]:
                                pts.append(pts[0])
                            poly = Polygon(pts)
                            if not poly.is_valid:
                                poly = poly.buffer(0)
                            if not poly.is_empty:
                                polys.append((name or "No-Drop Zone", poly))
    return lines, polys


def _is_south_or_west_of_line(lon: float, lat: float, line: LineString) -> bool:
    """Return True if (lon, lat) lies south or west of a monotonic/general boundary LineString."""
    coords = list(line.coords)
    minx, miny, maxx, maxy = line.bounds
    if not (minx - 5.0 <= lon <= maxx + 5.0 and miny - 5.0 <= lat <= maxy + 5.0):
        return False

    # Check south-of-line: interpolate lat_at_lon for segments spanning lon
    for i in range(len(coords) - 1):
        x1, y1 = coords[i][0], coords[i][1]
        x2, y2 = coords[i + 1][0], coords[i + 1][1]
        if (x1 <= lon <= x2) or (x2 <= lon <= x1):
            if abs(x2 - x1) < 1e-9:
                y_line = min(y1, y2)
            else:
                y_line = y1 + (lon - x1) * (y2 - y1) / (x2 - x1)
            if lat < y_line:
                return True

    # Check west-of-line: interpolate lon_at_lat for segments spanning lat
    for i in range(len(coords) - 1):
        x1, y1 = coords[i][0], coords[i][1]
        x2, y2 = coords[i + 1][0], coords[i + 1][1]
        if (y1 <= lat <= y2) or (y2 <= lat <= y1):
            if abs(y2 - y1) < 1e-9:
                x_line = min(x1, x2)
            else:
                x_line = x1 + (lat - y1) * (x2 - x1) / (y2 - y1)
            if lon < x_line:
                return True

    return False


def _distance_to_greenland_coast_nm(
    lat: float,
    lon: float,
    gl_geom: Any,
    bridge: MovingLinesBridge,
) -> Tuple[float, bool]:
    """Return (distance_to_coast_nm, is_on_land)."""
    pt = Point(lon, lat)
    is_on_land = gl_geom.contains(pt)
    polys = list(gl_geom.geoms) if isinstance(gl_geom, MultiPolygon) else [gl_geom]
    best_nm = float("inf")
    for poly in polys:
        _, coast_pt = nearest_points(pt, poly.exterior)
        d_nm = bridge.spherical_dist_nm(lat, lon, coast_pt.y, coast_pt.x)
        if d_nm < best_nm:
            best_nm = d_nm
    return best_nm, is_on_land


def run_dropsonde_check(
    plan: FlightPlan,
    config: CheckConfig,
    bridge: MovingLinesBridge,
) -> List[Finding]:
    """Validate dropsonde release points against Canada no-drop KMZ and Greenland 15 NM coast buffer."""
    findings: List[Finding] = []
    sondes = [sp for sp in plan.special_points if sp.sp_type == "drop_sonde"]
    if config.dropsonde_file:
        sondes.extend(_load_dropsondes_from_file(config.dropsonde_file))

    if not sondes:
        findings.append(
            Finding(
                check_id="dropsonde",
                severity=Severity.INFO,
                code="DROPSONDE_NONE_FOUND",
                message="No dropsonde points found in Special_points/Annotations (pass --dropsonde-file if external).",
            )
        )
        return findings

    nodrop_lines: List[Tuple[str, LineString]] = []
    nodrop_polys: List[Tuple[str, Polygon]] = []
    kmz_to_use = config.dropsonde_kmz_path
    if not kmz_to_use and _NURTURE_KMZ.is_file():
        ctx = f"{plan.campaign or ''} {plan.name or ''} {plan.source_path or ''}".lower()
        if "nurture" in ctx:
            kmz_to_use = str(_NURTURE_KMZ)
    if kmz_to_use:
        nodrop_lines, nodrop_polys = _parse_nodrop_kmz(kmz_to_use)

    gl_geom = _load_greenland_geom()
    gl_minx, gl_miny, gl_maxx, gl_maxy = gl_geom.bounds if gl_geom is not None else (0, 0, 0, 0)

    for sp in sondes:
        pt = Point(sp.lon, sp.lat)

        # 1. Canada no-drop line & village circles
        for lname, line in nodrop_lines:
            if _is_south_or_west_of_line(sp.lon, sp.lat, line):
                findings.append(
                    Finding(
                        check_id="dropsonde",
                        severity=Severity.ERROR,
                        code="DROPSONDE_IN_CANADA_NODROP",
                        message=(
                            f"Dropsonde '{sp.label}' ({sp.lat:.4f}, {sp.lon:.4f}) is south/west of the "
                            f"Canada no-drop boundary ('{lname}')."
                        ),
                        lat=sp.lat,
                        lon=sp.lon,
                        recommendation="Move dropsonde north/east of the Canada no-drop line.",
                        details={"label": sp.label, "boundary": lname},
                    )
                )

        for pname, poly in nodrop_polys:
            if poly.contains(pt):
                # Heuristic: small circles (< ~0.5 deg^2) are village awareness zones; large polygons are hard no-drop
                is_small_circle = poly.area < 0.25 or "village" in pname.lower() or "circle" in pname.lower()
                findings.append(
                    Finding(
                        check_id="dropsonde",
                        severity=Severity.WARNING if is_small_circle else Severity.ERROR,
                        code="DROPSONDE_NEAR_VILLAGE" if is_small_circle else "DROPSONDE_IN_CANADA_NODROP",
                        message=(
                            f"Dropsonde '{sp.label}' ({sp.lat:.4f}, {sp.lon:.4f}) falls inside "
                            f"{'village awareness circle' if is_small_circle else 'no-drop zone'} '{pname}'."
                        ),
                        lat=sp.lat,
                        lon=sp.lon,
                        recommendation=(
                            "Coordinate/deconflict drop with pilots around village."
                            if is_small_circle
                            else "Relocate dropsonde outside restricted no-drop polygon."
                        ),
                        details={"label": sp.label, "zone": pname},
                    )
                )

        # 2. Greenland 15 NM coastal buffer
        if gl_geom is not None and (gl_minx - 3.0 <= sp.lon <= gl_maxx + 3.0) and (gl_miny - 1.5 <= sp.lat <= gl_maxy + 1.5):
            dist_nm, on_land = _distance_to_greenland_coast_nm(sp.lat, sp.lon, gl_geom, bridge)
            if dist_nm < config.greenland_coast_buffer_nm:
                side = "onshore near coast" if on_land else "offshore near coast"
                findings.append(
                    Finding(
                        check_id="dropsonde",
                        severity=Severity.ERROR,
                        code="DROPSONDE_GREENLAND_COAST_BUFFER",
                        message=(
                            f"Dropsonde '{sp.label}' ({sp.lat:.4f}, {sp.lon:.4f}) is {dist_nm:.1f} NM from the "
                            f"Greenland coastline ({side}), violating the {config.greenland_coast_buffer_nm:.0f} NM coastal buffer."
                        ),
                        lat=sp.lat,
                        lon=sp.lon,
                        recommendation=(
                            f"Move dropsonde > {config.greenland_coast_buffer_nm:.0f} NM offshore over water "
                            f"or > {config.greenland_coast_buffer_nm:.0f} NM inland over the ice cap to avoid coastal villages."
                        ),
                        details={"label": sp.label, "coast_dist_nm": round(dist_nm, 2), "on_land": on_land},
                    )
                )

    return findings
