"""Generate realistic moving_lines-format Excel (.xlsx) and KML (.kml) sample flight plans."""

from __future__ import annotations

from pathlib import Path
from typing import Tuple

import openpyxl


def create_sample_flight_plans(output_dir: str | Path) -> Tuple[Path, Path]:
    """Write a sample moving_lines Excel workbook and KML file for testing & demos.

    The sample DC-8/P-3 research track departs Palmdale (KPMD, 2543 ft) heading west/NW
    over California and the Pacific with realistic intentional issues:
    - Crosses Restricted airspace (R-2508 / R-2515 / offshore Warning area)
    - Crosses KZLA / KZOA FIR boundary without a named waypoint
    - Flies an eastbound/westbound cruise leg violating the ATC odd/even rule
    - Has a slightly short descent buffer before returning to KPMD
    """
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    headers = [
        "WP", "Lat\n[+-90]", "Lon\n[+-180]", "Speed\n[m/s]", "delayT\n[min]",
        "Altitude\n[m]", "CumLegT\n[hh:mm]", "UTC\n[hh:mm]", "LocalT\n[hh:mm]",
        "LegT\n[hh:mm]", "Dist\n[km]", "CumDist\n[km]", "Dist\n[Nmi]",
        "CumDist\n[Nmi]", "Speed\n[kt]", "Altitude\n[kft]", "SZA\n[deg]",
        "AZI\n[deg]", "Bearing\n[deg]", "ClimbT\n[min]", "Comments",
        "WP names", "HdWind\n[kt]", "HdWind\n[m/s]", "Turn type",
        "TurnT\n[min]", "TimePt\n[hh:mm]",
    ]

    # (lat, lon, utc_h, alt_kft, speed_kts, name, comment)
    rows = [
        (34.6294, -118.0846, 15.00, 2.543, 180.0, "KPMD", "Depart Palmdale USAF Plant 42"),
        (35.3000, -117.4000, 15.20, 25.0, 280.0, "TOC01", "Fast climb into R-2508 complex"),
        (36.3500, -118.6000, 15.48, 25.0, 320.0, "WP03", "Sierra crest (westbound odd alt!)"),
        (36.9000, -121.8000, 16.05, 24.0, 320.0, "P1504", "Cross KZLA/KZOA FIR boundary"),
        (36.6000, -123.3000, 16.30, 24.0, 320.0, "OFFSH", "Offshore Pacific aerosol leg"),
        (34.9000, -121.9000, 16.75, 25.0, 320.0, "COAST", "Southbound coastal return"),
        (34.6800, -118.5500, 17.30, 25.0, 310.0, "TOD01", "Late top of descent"),
        (34.6294, -118.0846, 17.42, 2.543, 180.0, "KPMD", "Arrive Palmdale"),
    ]

    xlsx_path = out / "sample_dc8_flightplan.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "DC8 Flight path"
    ws.append(headers)
    # moving_lines metadata cells beyond header row
    ws.cell(1, 29, "2026-12-28")
    ws.cell(1, 30, "DEMO")
    ws.cell(1, 31, "Created with")
    ws.cell(2, 31, "moving_lines")
    ws.cell(3, 31, "1.71")

    for i, (lat, lon, utc_h, alt_kft, spd_kts, name, comment) in enumerate(rows, start=1):
        alt_m = alt_kft * 1000.0 / 3.28084
        spd_ms = spd_kts / 1.94384449246
        local_h = utc_h - 8.0
        ws.append([
            i, lat, lon, round(spd_ms, 2), 0.0, round(alt_m, 1),
            (utc_h - 15.0) / 24.0, utc_h / 24.0, local_h / 24.0,
            None, None, None, None, None, spd_kts, alt_kft,
            None, None, None, None, comment, name, 0.0, 0.0, "Flyby", 0.0, None,
        ])
    wb.save(xlsx_path)
    wb.close()

    # Matching moving_lines KML (note 10x altitude extrusion!)
    kml_path = out / "sample_dc8_flightplan.kml"
    pms = []
    for i, (lat, lon, utc_h, alt_kft, spd_kts, name, comment) in enumerate(rows, start=1):
        alt_m = alt_kft * 1000.0 / 3.28084
        spd_ms = spd_kts / 1.94384449246
        desc = (
            f"WP # {i}\nUTC[H]={utc_h:.2f}\nWPname={name}\n"
            f"Local[H]={utc_h - 8.0:.2f}\nspeed[m/s]={spd_ms:.2f}\n"
            f"delayT[min]=0.0\nTurn_type:Flyby\nComments:{comment}"
        )
        pms.append(
            f"    <Placemark><name>{name}</name><description>{desc}</description>"
            f"<Point><coordinates>{lon:.6f},{lat:.6f},{alt_m * 10.0:.1f}</coordinates></Point></Placemark>"
        )
    line_coords = " ".join(
        f"{lon:.6f},{lat:.6f},{(alt_kft * 1000.0 / 3.28084) * 10.0:.1f}"
        for lat, lon, _, alt_kft, _, _, _ in rows
    )
    kml_text = f"""<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
  <Document>
    <name>sample_dc8_flightplan</name>
    <Folder>
      <name>DC8 Flight path</name>
{chr(10).join(pms)}
      <Placemark><name>DC8 Flight path</name><LineString><coordinates>{line_coords}</coordinates></LineString></Placemark>
    </Folder>
  </Document>
</kml>
"""
    kml_path.write_text(kml_text, encoding="utf-8")
    return xlsx_path, kml_path
