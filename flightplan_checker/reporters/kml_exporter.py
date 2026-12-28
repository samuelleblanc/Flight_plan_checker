"""Annotated KML/KMZ exporter with track, flagged issues, FIR crossings, and intersected airspaces."""

from __future__ import annotations

import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import List

from ..models import CheckReport, Severity


def _add_style(doc: ET.Element, style_id: str, icon_color: str = "ffffffff", line_color: str = "ffffaa00", line_width: float = 2.5, poly_fill: str = "550000ff") -> None:
    st = ET.SubElement(doc, "Style", id=style_id)
    ic = ET.SubElement(st, "IconStyle")
    ET.SubElement(ic, "color").text = icon_color
    ET.SubElement(ic, "scale").text = "1.0"
    ls = ET.SubElement(st, "LineStyle")
    ET.SubElement(ls, "color").text = line_color
    ET.SubElement(ls, "width").text = str(line_width)
    ps = ET.SubElement(st, "PolyStyle")
    ET.SubElement(ps, "color").text = poly_fill


def _add_polygon_elem(parent: ET.Element, geom) -> None:
    polys = [geom] if geom.geom_type == "Polygon" else list(getattr(geom, "geoms", []))
    if len(polys) > 1:
        container = ET.SubElement(parent, "MultiGeometry")
    else:
        container = parent
    for poly in polys:
        if poly.geom_type != "Polygon":
            continue
        p_el = ET.SubElement(container, "Polygon")
        ob = ET.SubElement(p_el, "outerBoundaryIs")
        lr = ET.SubElement(ob, "LinearRing")
        coords = " ".join(f"{x:.6f},{y:.6f},0" for x, y in poly.exterior.coords)
        ET.SubElement(lr, "coordinates").text = coords


def export_annotated_kml(report: CheckReport, output_path: str | Path) -> Path:
    """Write an annotated .kml or .kmz highlighting issues, FIR crossings, and airspaces."""
    fp = report.flight_plan
    p = Path(output_path)
    p.parent.mkdir(parents=True, exist_ok=True)

    kml = ET.Element("kml", xmlns="http://www.opengis.net/kml/2.2")
    doc = ET.SubElement(kml, "Document")
    ET.SubElement(doc, "name").text = f"{fp.name} — Checked ({report.status})"

    # KML colors are aabbggrr
    _add_style(doc, "trackStyle", line_color="fff8bd38", line_width=3.5)
    _add_style(doc, "errStyle", icon_color="ff4444ef", line_color="ff4444ef", poly_fill="554444ef")
    _add_style(doc, "warnStyle", icon_color="ff0b9ef5", line_color="ff0b9ef5", poly_fill="440b9ef5")
    _add_style(doc, "okStyle", icon_color="ff5ec522", line_color="ff5ec522", poly_fill="335ec522")
    _add_style(doc, "sugStyle", icon_color="fffa8b38", line_color="fffa8b38")

    # 1. Flight Track folder
    f_track = ET.SubElement(doc, "Folder")
    ET.SubElement(f_track, "name").text = "Flight Track"
    pm_line = ET.SubElement(f_track, "Placemark")
    ET.SubElement(pm_line, "name").text = fp.name
    ET.SubElement(pm_line, "styleUrl").text = "#trackStyle"
    ls = ET.SubElement(pm_line, "LineString")
    ET.SubElement(ls, "tessellate").text = "1"
    ET.SubElement(ls, "coordinates").text = " ".join(
        f"{w.lon:.6f},{w.lat:.6f},{(w.effective_alt_m or 0.0):.1f}" for w in fp.waypoints
    )
    for w in fp.waypoints:
        pm = ET.SubElement(f_track, "Placemark")
        ET.SubElement(pm, "name").text = w.display_name
        ET.SubElement(pm, "description").text = (
            f"WP #{w.wp_number or w.index + 1}\nLat={w.lat:.5f}, Lon={w.lon:.5f}\n"
            f"Alt={w.effective_alt_ft:.0f} ft" if w.effective_alt_ft is not None else f"WP #{w.index + 1}"
        )
        pt = ET.SubElement(pm, "Point")
        ET.SubElement(pt, "coordinates").text = f"{w.lon:.6f},{w.lat:.6f},{(w.effective_alt_m or 0.0):.1f}"

    # 2. Flagged Issues folder
    if any(f.severity != Severity.INFO for f in report.findings):
        f_iss = ET.SubElement(doc, "Folder")
        ET.SubElement(f_iss, "name").text = "Flagged Issues"
        for f in report.findings:
            if f.severity == Severity.INFO or f.lat is None or f.lon is None:
                continue
            pm = ET.SubElement(f_iss, "Placemark")
            ET.SubElement(pm, "name").text = f"[{f.severity.value}] {f.code}"
            ET.SubElement(pm, "styleUrl").text = "#errStyle" if f.severity == Severity.ERROR else "#warnStyle"
            ET.SubElement(pm, "description").text = f"{f.message}\n\nRecommendation: {f.recommendation}"
            pt = ET.SubElement(pm, "Point")
            ET.SubElement(pt, "coordinates").text = f"{f.lon:.6f},{f.lat:.6f},0"

    # 3. FIR Crossings folder
    if report.fir_crossings:
        f_fir = ET.SubElement(doc, "Folder")
        ET.SubElement(f_fir, "name").text = "FIR Crossings"
        for c in report.fir_crossings:
            pm = ET.SubElement(f_fir, "Placemark")
            ET.SubElement(pm, "name").text = f"FIR {c.from_fir or 'OUT'} -> {c.to_fir or 'OUT'}"
            ET.SubElement(pm, "styleUrl").text = "#okStyle" if c.has_named_waypoint else "#errStyle"
            desc = (
                f"Leg {c.leg_index + 1}\nNearest WP: {c.nearest_wp_name} ({c.nearest_wp_dist_nm:.1f} NM)\n"
                f"Named WP present: {c.has_named_waypoint}"
            )
            if c.suggested_fix:
                desc += f"\nSuggested FAACIFP18 Fix: {c.suggested_fix[0]} ({c.suggested_fix[3]:.1f} NM)"
            ET.SubElement(pm, "description").text = desc
            pt = ET.SubElement(pm, "Point")
            ET.SubElement(pt, "coordinates").text = f"{c.lon:.6f},{c.lat:.6f},0"

            if c.suggested_fix and not c.has_named_waypoint:
                sid, slat, slon, sdist = c.suggested_fix
                pms = ET.SubElement(f_fir, "Placemark")
                ET.SubElement(pms, "name").text = f"Suggested: {sid}"
                ET.SubElement(pms, "styleUrl").text = "#sugStyle"
                ET.SubElement(pms, "description").text = f"Published FAACIFP18 fix {sid}, {sdist:.1f} NM from FIR crossing."
                pts = ET.SubElement(pms, "Point")
                ET.SubElement(pts, "coordinates").text = f"{slon:.6f},{slat:.6f},0"

    # 4. Intersected Airspaces folder
    if report.intersected_airspaces:
        f_air = ET.SubElement(doc, "Folder")
        ET.SubElement(f_air, "name").text = "Intersected Airspaces"
        for z in report.intersected_airspaces:
            pm = ET.SubElement(f_air, "Placemark")
            ET.SubElement(pm, "name").text = f"{z.name} ({z.airspace_type})"
            ET.SubElement(pm, "styleUrl").text = "#errStyle" if (z.is_hard_hazard or z.is_warning_or_danger) else "#warnStyle"
            ET.SubElement(pm, "description").text = (
                f"Type: {z.airspace_type}\nAltitude: {z.altitude_summary()}\n"
                f"Status: {z.status}\nSource: {z.source}"
            )
            _add_polygon_elem(pm, z.geometry)

    ET.indent(kml, space="  ")
    xml_bytes = ET.tostring(kml, encoding="utf-8", xml_declaration=True)
    if p.suffix.lower() == ".kmz":
        with zipfile.ZipFile(p, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("doc.kml", xml_bytes)
    else:
        p.write_bytes(xml_bytes)
    return p
