"""Canadian Class F Restricted/Danger/Advisory airspace loader using moving_lines data."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Dict, List, Optional

from ..models import AirspaceZone
from ..movinglines_bridge import MovingLinesBridge
from .geometry_utils import normalize_polygon_antimeridian, parse_altitude_limit


def _local_tag(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _classify_canadian_type(name: str) -> str:
    u = name.upper()
    if "CYR" in u:
        return "CYR"
    if "CYD" in u:
        return "CYD"
    if "CYA" in u:
        return "CYA"
    return "CAN_F"


def load_canadian_airspaces(
    path: Optional[str | Path] = None,
    include_advisory: bool = False,
    bridge: Optional[MovingLinesBridge] = None,
) -> List[AirspaceZone]:
    """Load Canadian Class F airspaces from moving_lines ``Canadian_classF_Airspaces.kmz``.

    Matches moving_lines ``plot_canadian_airspace.py`` behavior by focusing on CYR
    (restricted) and CYD (danger) zones by default, while also parsing floor/ceiling
    metadata from ``<SimpleData>`` tags for altitude-aware checking.
    """
    br = bridge or MovingLinesBridge()
    kmz_path = Path(path).expanduser().resolve() if path else br.canadian_kmz
    if not kmz_path or not kmz_path.is_file():
        return []

    if kmz_path.suffix.lower() == ".kmz":
        with zipfile.ZipFile(kmz_path, "r") as zf:
            kml_names = [n for n in zf.namelist() if n.lower().endswith(".kml")]
            if not kml_names:
                return []
            raw = zf.read(kml_names[0])
    else:
        raw = kmz_path.read_bytes()

    root = ET.fromstring(raw)
    zones: List[AirspaceZone] = []

    for pm in root.iter():
        if _local_tag(pm.tag) != "Placemark":
            continue
        name = ""
        meta: Dict[str, str] = {}
        for ch in pm:
            if _local_tag(ch.tag) == "name" and ch.text:
                name = ch.text.strip()
        for sd in pm.iter():
            if _local_tag(sd.tag) == "SimpleData":
                key = sd.attrib.get("name", "")
                if key and sd.text:
                    meta[key] = sd.text.strip()

        if not name:
            name = meta.get("Name", "CAN_AIRSPACE")
        atype = _classify_canadian_type(name)
        if atype == "CYA" and not include_advisory:
            continue

        lower_raw = meta.get("Base", "")
        upper_raw = meta.get("Top", "")
        lower_ft, lower_ref = parse_altitude_limit(lower_raw)
        upper_ft, upper_ref = parse_altitude_limit(upper_raw)

        for poly_el in pm.iter():
            if _local_tag(poly_el.tag) != "Polygon":
                continue
            outer_text = None
            for ob in poly_el.iter():
                if _local_tag(ob.tag) == "outerBoundaryIs":
                    for cel in ob.iter():
                        if _local_tag(cel.tag) == "coordinates" and cel.text:
                            outer_text = cel.text
                            break
            if not outer_text:
                continue
            pts = []
            for tok in outer_text.strip().split():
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
                    airspace_type=atype,
                    geometry=geom,
                    lower_ft=lower_ft,
                    upper_ft=upper_ft,
                    lower_raw=lower_raw,
                    upper_raw=upper_raw,
                    lower_ref=lower_ref,
                    upper_ref=upper_ref,
                    status="PUBLISHED",
                    controlling_agency=meta.get("Category", ""),
                    source=kmz_path.name,
                    metadata=meta,
                )
            )
    return zones
