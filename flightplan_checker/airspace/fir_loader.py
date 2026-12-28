"""FIR boundary loader for moving_lines bundled ``firs.kmz`` (or any FIR KML/KMZ)."""

from __future__ import annotations

import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import List, Optional, Tuple

from shapely.geometry import Polygon

from ..models import FIRZone
from ..movinglines_bridge import MovingLinesBridge
from .geometry_utils import normalize_polygon_antimeridian


def _local_tag(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _child_text(elem: ET.Element, name: str) -> str:
    for ch in elem:
        if _local_tag(ch.tag) == name and ch.text:
            return ch.text.strip()
    return ""


def _parse_coords(text: str) -> List[Tuple[float, float]]:
    pts: List[Tuple[float, float]] = []
    for tok in text.strip().split():
        parts = tok.split(",")
        if len(parts) < 2:
            continue
        try:
            pts.append((float(parts[0]), float(parts[1])))
        except ValueError:
            continue
    return pts


def load_firs(path: Optional[str | Path] = None, bridge: Optional[MovingLinesBridge] = None) -> List[FIRZone]:
    """Load FIR polygons from moving_lines ``firs.kmz`` or a user-specified KML/KMZ file."""
    br = bridge or MovingLinesBridge()
    fir_path = Path(path).expanduser().resolve() if path else br.firs_kmz
    if not fir_path or not fir_path.is_file():
        return []

    if fir_path.suffix.lower() == ".kmz":
        with zipfile.ZipFile(fir_path, "r") as zf:
            kml_names = [n for n in zf.namelist() if n.lower().endswith(".kml")]
            if not kml_names:
                raise ValueError(f"No KML found inside FIR archive: {fir_path}")
            raw = zf.read(kml_names[0])
    else:
        raw = fir_path.read_bytes()

    root = ET.fromstring(raw)
    zones: List[FIRZone] = []

    for pm in root.iter():
        if _local_tag(pm.tag) != "Placemark":
            continue
        code = _child_text(pm, "name") or "UNKNOWN"
        desc = _child_text(pm, "description") or code
        # Handle both <Polygon> and closed <LineString> (moving_lines firs.kmz uses LineString loops!).
        geom = None
        for sub in pm.iter():
            tag = _local_tag(sub.tag)
            if tag == "Polygon":
                for c_el in sub.iter():
                    if _local_tag(c_el.tag) == "coordinates" and c_el.text:
                        pts = _parse_coords(c_el.text)
                        geom = normalize_polygon_antimeridian(pts)
                        break
                if geom is not None:
                    break
            elif tag == "LineString":
                for c_el in sub.iter():
                    if _local_tag(c_el.tag) == "coordinates" and c_el.text:
                        pts = _parse_coords(c_el.text)
                        if len(pts) >= 3:
                            geom = normalize_polygon_antimeridian(pts)
                        break
                if geom is not None:
                    break

        if geom is None or geom.is_empty:
            continue
        if not isinstance(geom, Polygon) and geom.geom_type != "MultiPolygon":
            continue
        zones.append(FIRZone(code=code.strip(), name=desc.strip(), geometry=geom, source=fir_path.name))

    return zones
