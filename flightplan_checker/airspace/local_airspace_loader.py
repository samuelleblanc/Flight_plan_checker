"""Loader for user-supplied local airspace files: GeoJSON, KML/KMZ, and OpenAir (.air)."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Tuple

from shapely.geometry import shape

from ..models import AirspaceZone
from .geometry_utils import make_circle_polygon, normalize_polygon_antimeridian, parse_altitude_limit


def _local_tag(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _infer_type(name: str, explicit: str = "") -> str:
    e = (explicit or "").strip().upper()
    if e:
        if e in {"RESTRICTED", "R"}:
            return "R"
        if e in {"WARNING", "W"}:
            return "W"
        if e in {"PROHIBITED", "P"}:
            return "P"
        if e in {"ALERT", "A"}:
            return "A"
        if e in {"MOA", "M"}:
            return "M"
        if e in {"DANGER", "D"}:
            return "D"
        return e
    u = name.upper()
    if re.search(r"\bR[- ]?\d", u) or "RESTRICT" in u or "CYR" in u:
        return "R"
    if re.search(r"\bW[- ]?\d", u) or "WARNING" in u:
        return "W"
    if re.search(r"\bP[- ]?\d", u) or "PROHIBIT" in u:
        return "P"
    if "DANGER" in u or "CYD" in u:
        return "D"
    if "MOA" in u:
        return "M"
    if "ALERT" in u:
        return "A"
    return "CUSTOM"


def _load_geojson(path: Path) -> List[AirspaceZone]:
    data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    features = data.get("features", []) if data.get("type") == "FeatureCollection" else [data]
    zones: List[AirspaceZone] = []
    for f in features:
        geom_dict = f.get("geometry")
        if not geom_dict:
            continue
        try:
            geom = shape(geom_dict)
        except Exception:
            continue
        if not geom.is_valid:
            geom = geom.buffer(0)
        if geom.is_empty:
            continue
        props: Dict[str, Any] = f.get("properties") or {}
        name = str(props.get("name") or props.get("NAME") or props.get("designator") or path.stem)
        explicit_type = str(props.get("type") or props.get("airspace_type") or props.get("class") or "")
        lo_raw = str(props.get("lower") or props.get("lower_limit") or props.get("floor") or props.get("Base") or "")
        hi_raw = str(props.get("upper") or props.get("upper_limit") or props.get("ceiling") or props.get("Top") or "")
        lo_ft, lo_ref = parse_altitude_limit(lo_raw)
        hi_ft, hi_ref = parse_altitude_limit(hi_raw)
        zones.append(
            AirspaceZone(
                name=name,
                airspace_type=_infer_type(name, explicit_type),
                geometry=geom,
                lower_ft=lo_ft,
                upper_ft=hi_ft,
                lower_raw=lo_raw,
                upper_raw=hi_raw,
                lower_ref=lo_ref,
                upper_ref=hi_ref,
                status=str(props.get("status") or "LOCAL").upper(),
                source=path.name,
                metadata=props,
            )
        )
    return zones


def _load_kml_kmz(path: Path) -> List[AirspaceZone]:
    if path.suffix.lower() == ".kmz":
        with zipfile.ZipFile(path, "r") as zf:
            kml_names = [n for n in zf.namelist() if n.lower().endswith(".kml")]
            if not kml_names:
                return []
            raw = zf.read(kml_names[0])
    else:
        raw = path.read_bytes()
    root = ET.fromstring(raw)
    zones: List[AirspaceZone] = []
    for pm in root.iter():
        if _local_tag(pm.tag) != "Placemark":
            continue
        name = ""
        desc = ""
        meta: Dict[str, str] = {}
        for ch in pm:
            t = _local_tag(ch.tag)
            if t == "name" and ch.text:
                name = ch.text.strip()
            elif t == "description" and ch.text:
                desc = ch.text.strip()
        for sd in pm.iter():
            if _local_tag(sd.tag) == "SimpleData":
                k = sd.attrib.get("name", "")
                if k and sd.text:
                    meta[k] = sd.text.strip()
        name = name or meta.get("Name") or path.stem
        lo_raw = meta.get("Base") or meta.get("floor") or ""
        hi_raw = meta.get("Top") or meta.get("ceiling") or ""
        lo_ft, lo_ref = parse_altitude_limit(lo_raw)
        hi_ft, hi_ref = parse_altitude_limit(hi_raw)
        for poly_el in pm.iter():
            if _local_tag(poly_el.tag) != "Polygon":
                continue
            outer_txt = None
            for cel in poly_el.iter():
                if _local_tag(cel.tag) == "coordinates" and cel.text:
                    outer_txt = cel.text
                    break
            if not outer_txt:
                continue
            pts: List[Tuple[float, float]] = []
            for tok in outer_txt.strip().split():
                parts = tok.split(",")
                if len(parts) >= 2:
                    try:
                        pts.append((float(parts[0]), float(parts[1])))
                    except ValueError:
                        continue
            geom = normalize_polygon_antimeridian(pts)
            if geom is None or geom.is_empty:
                continue
            zones.append(
                AirspaceZone(
                    name=name,
                    airspace_type=_infer_type(name, meta.get("Category", "")),
                    geometry=geom,
                    lower_ft=lo_ft,
                    upper_ft=hi_ft,
                    lower_raw=lo_raw,
                    upper_raw=hi_raw,
                    lower_ref=lo_ref,
                    upper_ref=hi_ref,
                    status="LOCAL",
                    source=path.name,
                    metadata={**meta, "description": desc} if desc else meta,
                )
            )
    return zones


def _parse_openair_coord(coord_str: str) -> Tuple[float, float] | None:
    """Parse OpenAir coordinate like '49:30:00 N 123:15:30 W' into (lat, lon)."""
    m = re.match(
        r"(\d+):(\d+):(\d+(?:\.\d+)?)\s*([NS])\s+(\d+):(\d+):(\d+(?:\.\d+)?)\s*([EW])",
        coord_str.strip(),
        flags=re.IGNORECASE,
    )
    if not m:
        return None
    lat = int(m.group(1)) + int(m.group(2)) / 60.0 + float(m.group(3)) / 3600.0
    if m.group(4).upper() == "S":
        lat = -lat
    lon = int(m.group(5)) + int(m.group(6)) / 60.0 + float(m.group(7)) / 3600.0
    if m.group(8).upper() == "W":
        lon = -lon
    return lat, lon


def _load_openair(path: Path) -> List[AirspaceZone]:
    """Parse OpenAir (.air/.txt) airspace definitions."""
    zones: List[AirspaceZone] = []
    cur: Dict[str, Any] = {}
    pts: List[Tuple[float, float]] = []
    center: Tuple[float, float] | None = None
    circle_nm: float | None = None

    def _flush() -> None:
        nonlocal cur, pts, center, circle_nm
        if not cur:
            return
        geom = None
        if circle_nm is not None and center is not None:
            geom = make_circle_polygon(center[0], center[1], circle_nm)
        elif len(pts) >= 3:
            geom = normalize_polygon_antimeridian([(lon, lat) for lat, lon in pts])
        if geom is not None and not geom.is_empty:
            name = cur.get("name", "OPENAIR")
            atype = _infer_type(name, cur.get("class", ""))
            lo_raw = cur.get("floor", "")
            hi_raw = cur.get("ceiling", "")
            lo_ft, lo_ref = parse_altitude_limit(lo_raw)
            hi_ft, hi_ref = parse_altitude_limit(hi_raw)
            zones.append(
                AirspaceZone(
                    name=name,
                    airspace_type=atype,
                    geometry=geom,
                    lower_ft=lo_ft,
                    upper_ft=hi_ft,
                    lower_raw=lo_raw,
                    upper_raw=hi_raw,
                    lower_ref=lo_ref,
                    upper_ref=hi_ref,
                    status="LOCAL",
                    source=path.name,
                )
            )
        cur = {}
        pts = []
        center = None
        circle_nm = None

    for raw_line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw_line.split("*", 1)[0].strip()
        if not line:
            continue
        if line.startswith("AC "):
            _flush()
            cur = {"class": line[3:].strip()}
        elif line.startswith("AN "):
            cur["name"] = line[3:].strip()
        elif line.startswith("AL "):
            cur["floor"] = line[3:].strip()
        elif line.startswith("AH "):
            cur["ceiling"] = line[3:].strip()
        elif line.startswith("DP "):
            c = _parse_openair_coord(line[3:])
            if c:
                pts.append(c)
        elif line.startswith("V X="):
            c = _parse_openair_coord(line[4:])
            if c:
                center = c
        elif line.startswith("DC "):
            try:
                circle_nm = float(line[3:].strip())
            except ValueError:
                pass
    _flush()
    return zones


def load_local_airspaces(path: str | Path) -> List[AirspaceZone]:
    """Dispatch loader for user-supplied GeoJSON, KML/KMZ, or OpenAir airspace files."""
    p = Path(path).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(f"Local airspace file not found: {p}")
    suf = p.suffix.lower()
    if suf in {".geojson", ".json"}:
        return _load_geojson(p)
    if suf in {".kml", ".kmz"}:
        return _load_kml_kmz(p)
    if suf in {".air", ".txt", ".openair"}:
        return _load_openair(p)
    raise ValueError(f"Unsupported local airspace format '{suf}'. Use .geojson, .kml, .kmz, or .air.")
