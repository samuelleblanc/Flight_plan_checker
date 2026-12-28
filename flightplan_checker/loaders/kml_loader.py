"""KML/KMZ flight plan loader supporting moving_lines save2kml output and generic tracks."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from ..models import FlightPlan, SpecialPoint, Waypoint
from ..movinglines_bridge import MovingLinesBridge


_IGNORED_FOLDERS = {"annotations", "drop sondes", "free-form points", "free form", "polygons"}


def _local_tag(tag: str) -> str:
    """Strip XML namespace prefix from ElementTree tag."""
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _find_child_text(elem: ET.Element, name: str) -> Optional[str]:
    for ch in elem:
        if _local_tag(ch.tag) == name and ch.text:
            return ch.text.strip()
    return None


def _parse_coord_tuples(text: str) -> List[Tuple[float, float, Optional[float]]]:
    """Parse KML <coordinates> string into list of (lon, lat, alt_or_None)."""
    pts: List[Tuple[float, float, Optional[float]]] = []
    for token in text.strip().split():
        parts = token.split(",")
        if len(parts) < 2:
            continue
        try:
            lon = float(parts[0])
            lat = float(parts[1])
            alt = float(parts[2]) if len(parts) >= 3 and parts[2] != "" else None
            pts.append((lon, lat, alt))
        except ValueError:
            continue
    return pts


def _parse_ml_description(desc: str) -> Dict[str, str]:
    """Extract key=value / key:value fields from moving_lines KML placemark descriptions."""
    fields: Dict[str, str] = {}
    if not desc:
        return fields
    # Strip basic HTML tags if wrapped
    clean = re.sub(r"<br\s*/?>", "\n", desc, flags=re.IGNORECASE)
    clean = re.sub(r"<[^>]+>", "", clean)
    for line in clean.splitlines():
        s = line.strip()
        if not s:
            continue
        m_wp = re.match(r"^WP\s*#\s*(\d+)$", s, flags=re.IGNORECASE)
        if m_wp:
            fields["wp_number"] = m_wp.group(1)
            continue
        if "=" in s:
            k, v = s.split("=", 1)
            fields[k.strip().lower()] = v.strip()
        elif ":" in s:
            k, v = s.split(":", 1)
            fields[k.strip().lower()] = v.strip()
    return fields


def _safe_float(val: Optional[str]) -> Optional[float]:
    if not val:
        return None
    try:
        f = float(val)
        return None if f != f else f
    except ValueError:
        return None


def _extract_kml_bytes(path: Path) -> Tuple[bytes, str]:
    suffix = path.suffix.lower()
    if suffix == ".kmz":
        with zipfile.ZipFile(path, "r") as zf:
            kml_names = [n for n in zf.namelist() if n.lower().endswith(".kml")]
            if not kml_names:
                raise ValueError(f"No .kml file found inside KMZ archive: {path}")
            # Prefer doc.kml if present
            chosen = next((n for n in kml_names if Path(n).name.lower() == "doc.kml"), kml_names[0])
            return zf.read(chosen), "kmz"
    return path.read_bytes(), "kml"


def _collect_container_placemarks(elem: ET.Element) -> Tuple[List[ET.Element], List[ET.Element]]:
    """Collect direct Point placemarks and LineString placemarks in a Folder/Document."""
    points: List[ET.Element] = []
    lines: List[ET.Element] = []
    for ch in elem:
        tag = _local_tag(ch.tag)
        if tag == "Placemark":
            has_point = any(_local_tag(sub.tag) == "Point" for sub in ch.iter())
            has_line = any(_local_tag(sub.tag) == "LineString" for sub in ch.iter())
            if has_point:
                points.append(ch)
            if has_line:
                lines.append(ch)
    return points, lines


def _extract_geom_coords(placemark: ET.Element, geom_tag: str) -> List[Tuple[float, float, Optional[float]]]:
    for sub in placemark.iter():
        if _local_tag(sub.tag) == geom_tag:
            for c_el in sub.iter():
                if _local_tag(c_el.tag) == "coordinates" and c_el.text:
                    return _parse_coord_tuples(c_el.text)
    return []


def _build_waypoints_from_container(
    points: List[ET.Element],
    lines: List[ET.Element],
    bridge: MovingLinesBridge,
) -> Tuple[List[Waypoint], bool]:
    """Convert KML Placemark points/lines to Waypoints. Returns (waypoints, is_ml_kml)."""
    wps: List[Waypoint] = []
    is_ml = False

    if points:
        for i, pm in enumerate(points):
            coords = _extract_geom_coords(pm, "Point")
            if not coords:
                continue
            lon, lat, raw_alt = coords[0]
            name = _find_child_text(pm, "name") or ""
            desc = _find_child_text(pm, "description") or ""
            kv = _parse_ml_description(desc)
            if "utc[h]" in kv or "wpname" in kv or "wp_number" in kv:
                is_ml = True

            # moving_lines save2kml writes altitude*10 [m] for Google Earth extrusion.
            alt_m = raw_alt
            if alt_m is not None and is_ml:
                alt_m = alt_m / 10.0
            elif "alt[m]" in kv:
                alt_m = _safe_float(kv["alt[m]"])
            elif "alt_m" in kv:
                alt_m = _safe_float(kv["alt_m"])

            alt_kft = alt_m * 3.28084 / 1000.0 if alt_m is not None else None
            if "alt_kft" in kv and _safe_float(kv["alt_kft"]) is not None:
                alt_kft = _safe_float(kv["alt_kft"])
                alt_m = alt_kft * 1000.0 / 3.28084

            wp_name = kv.get("wpname") or name
            wp_num_f = _safe_float(kv.get("wp_number"))
            wp_num = int(round(wp_num_f)) if wp_num_f is not None else i + 1
            speed_ms = _safe_float(kv.get("speed[m/s]"))
            speed_kts = speed_ms * 1.94384449246 if speed_ms is not None else None
            utc_h = _safe_float(kv.get("utc[h]"))
            local_h = _safe_float(kv.get("local[h]"))
            delay_min = _safe_float(kv.get("delayt[min]")) or 0.0
            climb_min = _safe_float(kv.get("climbt[min]"))
            bearing = _safe_float(kv.get("bearing[deg]"))
            cum_dist_km = _safe_float(kv.get("cumdist[km]"))
            turn_type = kv.get("turn_type", "")
            comments = kv.get("comments", "")

            wps.append(
                Waypoint(
                    index=len(wps),
                    wp_number=wp_num,
                    name=wp_name,
                    lat=lat,
                    lon=lon,
                    alt_m=alt_m,
                    alt_kft=alt_kft,
                    speed_ms=speed_ms,
                    speed_kts=speed_kts,
                    delay_min=delay_min,
                    utc_hours=utc_h,
                    local_hours=local_h,
                    cum_dist_nm=cum_dist_km * 0.539957 if cum_dist_km is not None else None,
                    bearing_deg=bearing,
                    climb_time_min=climb_min,
                    turn_type=turn_type if turn_type.lower() not in {"none", "nan"} else "",
                    comments=comments,
                )
            )

        # Sort by moving_lines wp_number if explicitly present and out of order
        if is_ml and all(w.wp_number is not None for w in wps):
            wps.sort(key=lambda w: w.wp_number or 0)
            for idx, w in enumerate(wps):
                w.index = idx

    elif lines:
        # Pure LineString flight plan track (no Point placemarks)
        coords = _extract_geom_coords(lines[0], "LineString")
        for i, (lon, lat, raw_alt) in enumerate(coords):
            alt_m = raw_alt if raw_alt is not None and raw_alt != 0.0 else None
            alt_kft = alt_m * 3.28084 / 1000.0 if alt_m is not None else None
            wps.append(
                Waypoint(
                    index=i,
                    wp_number=i + 1,
                    name="",
                    lat=lat,
                    lon=lon,
                    alt_m=alt_m,
                    alt_kft=alt_kft,
                )
            )

    # Check if there is a moving_lines LineString with higher precision / verify alt scale
    if points and not is_ml and lines:
        line_name = _find_child_text(lines[0], "name") or ""
        if line_name:
            # If all raw altitudes look like moving_lines 10x extrusion (> 55 km = >180 kft)
            alts = [w.alt_m for w in wps if w.alt_m is not None]
            if alts and max(alts) > 25000.0:
                for w in wps:
                    if w.alt_m is not None:
                        w.alt_m = w.alt_m / 10.0
                        w.alt_kft = w.alt_m * 3.28084 / 1000.0

    return wps, is_ml


def load_kml_flight_plans(
    path: str | Path,
    track_name: Optional[str] = None,
    bridge: Optional[MovingLinesBridge] = None,
) -> List[FlightPlan]:
    """Load one or more FlightPlan tracks from a KML or KMZ file."""
    p = Path(path).expanduser().resolve()
    raw_bytes, src_fmt = _extract_kml_bytes(p)
    br = bridge or MovingLinesBridge()
    root = ET.fromstring(raw_bytes)

    plans: List[FlightPlan] = []

    # First check Folders (multi-aircraft moving_lines KML/KMZ puts each aircraft in a Folder).
    folders = [el for el in root.iter() if _local_tag(el.tag) == "Folder"]
    for fld in folders:
        fname = _find_child_text(fld, "name") or p.stem
        if track_name is not None and fname != track_name:
            continue
        if track_name is None and fname.strip().lower() in _IGNORED_FOLDERS:
            continue
        pts, lines = _collect_container_placemarks(fld)
        if not pts and not lines:
            continue
        wps, is_ml = _build_waypoints_from_container(pts, lines, br)
        if len(wps) < 2:
            continue
        profile = br.match_platform(fname) or br.match_platform(p.stem)
        plans.append(
            FlightPlan(
                name=fname,
                source_path=str(p),
                source_format=src_fmt,
                sheet_name=fname,
                waypoints=wps,
                platform_name=profile.platform if profile else None,
                metadata={"moving_lines_kml": is_ml},
            )
        )

    # Fallback: single-aircraft Document or root Placemarks directly under Document/kml.
    if not plans:
        containers = [el for el in root.iter() if _local_tag(el.tag) == "Document"] or [root]
        for cont in containers:
            cname = _find_child_text(cont, "name") or p.stem
            if track_name is not None and cname != track_name:
                continue
            pts, lines = _collect_container_placemarks(cont)
            if not pts and not lines:
                continue
            wps, is_ml = _build_waypoints_from_container(pts, lines, br)
            if len(wps) < 2:
                continue
            profile = br.match_platform(cname) or br.match_platform(p.stem)
            plans.append(
                FlightPlan(
                    name=cname,
                    source_path=str(p),
                    source_format=src_fmt,
                    sheet_name=cname,
                    waypoints=wps,
                    platform_name=profile.platform if profile else None,
                    metadata={"moving_lines_kml": is_ml},
                )
            )

    # Extract dropsondes from Annotations / Drop Sondes folders if present
    drop_sondes: List[SpecialPoint] = []
    for fld in folders:
        fname = (_find_child_text(fld, "name") or "").strip().lower()
        if fname in {"drop sondes", "dropsondes", "annotations"}:
            for pm in fld.iter():
                if _local_tag(pm.tag) != "Placemark":
                    continue
                coords = _extract_geom_coords(pm, "Point")
                if not coords:
                    continue
                lon, lat, _ = coords[0]
                lbl = _find_child_text(pm, "name") or f"DS{len(drop_sondes) + 1:02d}"
                desc = _find_child_text(pm, "description") or ""
                if fname == "annotations" and "drop" not in lbl.lower() and "drop" not in desc.lower():
                    continue
                drop_sondes.append(
                    SpecialPoint(label=lbl, sp_type="drop_sonde", lat=lat, lon=lon, comment=desc)
                )

    if drop_sondes and plans:
        for pl in plans:
            pl.special_points.extend(drop_sondes)

    if not plans:
        raise ValueError(f"No valid flight plan tracks (with >=2 points) found in {p}")
    return plans
