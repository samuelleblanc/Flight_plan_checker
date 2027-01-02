"""Tests for flight planning guidance checks: FL290/FL430, leg spacing, naming/rounding, and dropsondes."""

from pathlib import Path

import openpyxl
from shapely.geometry import Polygon

from flightplan_checker.checks import run_checks
from flightplan_checker.loaders import compute_legs, load_flight_plans
from flightplan_checker.models import CheckConfig, FIRZone, FlightPlan, SpecialPoint, Waypoint


def _make_plan(wps, special_points=None, name="N777"):
    plan = FlightPlan(
        name=name,
        source_path="mem.xlsx",
        source_format="excel",
        waypoints=wps,
        special_points=special_points or [],
    )
    compute_legs(plan)
    return plan


def test_canadian_fl290_and_nat_fl430():
    firs = [
        FIRZone("CZYZ", "Toronto", Polygon([(-85, 42), (-75, 42), (-75, 55), (-85, 55), (-85, 42)])),
        FIRZone("CZQX", "Gander Oceanic", Polygon([(-60, 42), (-40, 42), (-40, 60), (-60, 60), (-60, 42)])),
    ]
    # Leg 1 inside CZYZ at FL250 (below FL290 -> ERROR)
    # Leg 2 inside CZQX at FL400 (below FL430 -> WARNING)
    plan = _make_plan([
        Waypoint(0, 45.0, -82.0, alt_kft=25.0, name="FIX01"),
        Waypoint(1, 45.0, -78.0, alt_kft=25.0, name="FIX02"),
        Waypoint(2, 45.0, -55.0, alt_kft=40.0, name="FIX03"),
        Waypoint(3, 45.0, -45.0, alt_kft=40.0, name="FIX04"),
    ])
    cfg = CheckConfig(enabled_checks=["altitude"], use_faacifp=False)
    rep = run_checks(plan, config=cfg, firs=firs, airspaces=[])
    codes = {f.code for f in rep.findings}
    assert "CANADIAN_ADSB_MIN_ALT" in codes
    assert "NAT_ALT_BELOW_FL430" in codes


def test_long_leg_and_waypoint_naming_and_rounding():
    # Leg 1: ~540 NM (>450 NM -> LEG_TOO_LONG)
    # WP0: 'N2102' (numbered, starts with 'N') -> WP_FORBIDDEN_INITIAL_LETTER, raw_lon '-76 21.60' -> missing leading zero
    # WP1: 'H9901' (numbered, starts with 'H') -> WP_FORBIDDEN_INITIAL_LETTER, not rounded to 0.1 min, repeated across flights
    # WP2-WP4: full names 'EXACT', 'SATPT', 'HAVEN' -> must NOT trigger WP_FORBIDDEN_INITIAL_LETTER
    plan = _make_plan([
        Waypoint(0, 40.0, -76.36, utc_hours=12.0, alt_kft=40.0, name="N2102", raw_lon_str="-76 21.60"),
        Waypoint(1, 49.0, -76.124, utc_hours=13.2, alt_kft=40.0, name="H9901"),
        Waypoint(2, 49.5, -75.0, utc_hours=13.5, alt_kft=40.0, name="EXACT"),
        Waypoint(3, 50.0, -74.0, utc_hours=13.8, alt_kft=40.0, name="SATPT"),
        Waypoint(4, 50.5, -73.0, utc_hours=14.1, alt_kft=40.0, name="HAVEN"),
    ])
    cfg = CheckConfig(
        enabled_checks=["waypoints", "physics"],
        use_faacifp=False,
        prior_waypoint_names=["H9901"],
    )
    rep = run_checks(plan, config=cfg, firs=[], airspaces=[])
    codes = {f.code for f in rep.findings}
    assert "LEG_TOO_LONG" in codes
    assert "WP_FORBIDDEN_INITIAL_LETTER" in codes
    assert "WP_LON_MISSING_LEADING_ZERO" in codes
    assert "WP_COORD_NOT_TENTH_MIN" in codes
    assert "WP_REPEATED_ACROSS_FLIGHTS" in codes
    forbidden_wps = {f.wp_index for f in rep.findings if f.code == "WP_FORBIDDEN_INITIAL_LETTER"}
    assert forbidden_wps == {0, 1}


def test_special_points_excel_loader_and_dropsonde_checks(tmp_path: Path):
    # Create an Excel workbook with a Special_points tab
    xlsx_p = tmp_path / "with_drops.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "N777"
    ws.append(["WP", "Lat\n[+-90]", "Lon\n[+-180]", "Altitude\n[kft]", "WP names"])
    ws.append([1, 60.0, -85.0, 40.0, "ALPHA"])
    ws.append([2, 65.0, -50.0, 40.0, "BRAVO"])

    wsp = wb.create_sheet("Special_points")
    wsp.append(["Label", "Type", "Lat[deg]", "Lon[deg]", "Aircraft_tab"])
    # DS01: south/west of Canada no-drop line
    wsp.append(["DS01", "drop_sonde", 54.0, -86.0, "N777"])
    # DS02: inside village circle
    wsp.append(["DS02", "drop_sonde", 61.0, -80.0, "N777"])
    # DS03: ~3 NM off Greenland west coast (Nuuk area ~64.18N, -51.72W -> -51.85W is very close to coast!)
    wsp.append(["DS03", "drop_sonde", 64.18, -51.85, "N777"])
    # DS04: deep on Greenland ice cap (> 50 NM inland)
    wsp.append(["DS04", "drop_sonde", 72.0, -40.0, "N777"])
    wb.save(xlsx_p)
    wb.close()

    # Create a mock Canada no-drop KML with a red line and a small village circle
    kmz_kml = tmp_path / "canada_nodrop.kml"
    kmz_kml.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
  <Document>
    <Placemark>
      <name>Canada No-Drop Line</name>
      <LineString><coordinates>-95.0,60.0,0 -80.0,55.0,0 -70.0,50.0,0</coordinates></LineString>
    </Placemark>
    <Placemark>
      <name>Village Awareness Circle</name>
      <Polygon><outerBoundaryIs><LinearRing><coordinates>
        -80.2,60.9,0 -79.8,60.9,0 -79.8,61.1,0 -80.2,61.1,0 -80.2,60.9,0
      </coordinates></LinearRing></outerBoundaryIs></Polygon>
    </Placemark>
  </Document>
</kml>""",
        encoding="utf-8",
    )

    plans = load_flight_plans(xlsx_p)
    assert len(plans) == 1
    assert len(plans[0].special_points) == 4

    cfg = CheckConfig(
        enabled_checks=["dropsonde"],
        use_faacifp=False,
        dropsonde_kmz_path=str(kmz_kml),
        greenland_coast_buffer_nm=15.0,
    )
    rep = run_checks(plans[0], config=cfg, firs=[], airspaces=[])
    codes_by_lbl = [(f.details.get("label"), f.code) for f in rep.findings]
    assert ("DS01", "DROPSONDE_IN_CANADA_NODROP") in codes_by_lbl
    assert ("DS02", "DROPSONDE_NEAR_VILLAGE") in codes_by_lbl
    assert ("DS03", "DROPSONDE_GREENLAND_COAST_BUFFER") in codes_by_lbl
    # DS04 on the central ice cap should not be flagged
    assert not any(lbl == "DS04" for lbl, _ in codes_by_lbl)


def test_nurture_kmz_scoping_and_real_data():
    # Dropsonde south of the real 'No-Drop Zone' red line (48.0N, -80.0W)
    # and one north of the line over Hudson Bay (59.0N, -85.0W)
    sondes = [
        SpecialPoint("DS_SOUTH", "drop_sonde", 48.0, -80.0),
        SpecialPoint("DS_BAY", "drop_sonde", 59.0, -85.0),
    ]
    wps = [Waypoint(0, 50.0, -85.0, alt_kft=40.0, name="ALPHA"), Waypoint(1, 60.0, -80.0, alt_kft=40.0, name="BRAVO")]

    nurture_plan = FlightPlan(
        name="N777", source_path="mem.xlsx", source_format="excel",
        waypoints=wps, special_points=sondes, campaign="NURTURE2027",
    )
    other_plan = FlightPlan(
        name="N777", source_path="mem.xlsx", source_format="excel",
        waypoints=wps, special_points=sondes, campaign="ARCSIX",
    )
    cfg = CheckConfig(enabled_checks=["dropsonde"], use_faacifp=False)

    rep_n = run_checks(nurture_plan, config=cfg, firs=[], airspaces=[])
    assert any(f.code == "DROPSONDE_IN_CANADA_NODROP" and f.details.get("label") == "DS_SOUTH" for f in rep_n.findings)
    assert not any(f.details.get("label") == "DS_BAY" for f in rep_n.findings)

    # Should NOT apply NURTURE KMZ when campaign is ARCSIX
    rep_o = run_checks(other_plan, config=cfg, firs=[], airspaces=[])
    assert not any(f.code == "DROPSONDE_IN_CANADA_NODROP" for f in rep_o.findings)


def test_duration_feasibility_and_curfews():
    cfg = CheckConfig(enabled_checks=["airport"], use_faacifp=False, departure_alt_ft=100.0, arrival_alt_ft=100.0)

    # 1. NURTURE 12.2 hr + takeoff 05:30 local + landing 22:30 local
    p_long = FlightPlan(
        name="N777", source_path="mem.xlsx", source_format="excel", campaign="NURTURE2027",
        waypoints=[
            Waypoint(0, 37.0, -76.0, utc_hours=10.5, local_hours=5.5, alt_kft=0.1, name="KLFI"),
            Waypoint(1, 50.0, -80.0, utc_hours=16.5, local_hours=11.5, alt_kft=40.0, name="MIDPT"),
            Waypoint(2, 37.0, -76.0, utc_hours=22.7, local_hours=22.5, alt_kft=0.1, name="KLFI"),
        ],
    )
    compute_legs(p_long)
    rep1 = run_checks(p_long, config=cfg, firs=[], airspaces=[])
    c1 = {f.code for f in rep1.findings}
    assert "FLIGHT_DURATION_EXCEEDS_MAX" in c1
    assert "TAKEOFF_BEFORE_CURFEW" in c1
    assert "LANDING_AFTER_CURFEW" in c1

    # 2. NURTURE 11.6 hr (between 11.4 and 12.0 -> warning)
    p_near = FlightPlan(
        name="N777", source_path="mem.xlsx", source_format="excel", campaign="NURTURE2027",
        waypoints=[
            Waypoint(0, 37.0, -76.0, utc_hours=12.0, local_hours=7.0, alt_kft=0.1, name="KLFI"),
            Waypoint(1, 50.0, -80.0, utc_hours=17.8, local_hours=12.8, alt_kft=40.0, name="MIDPT"),
            Waypoint(2, 37.0, -76.0, utc_hours=23.6, local_hours=18.6, alt_kft=0.1, name="KLFI"),
        ],
    )
    compute_legs(p_near)
    rep2 = run_checks(p_near, config=cfg, firs=[], airspaces=[])
    c2 = {f.code for f in rep2.findings}
    assert "FLIGHT_DURATION_NEAR_MAX" in c2
    assert "FLIGHT_DURATION_EXCEEDS_MAX" not in c2

    # 3. Goose Bay (CYYR) 8.5 hr -> FLIGHT_DURATION_BASE_LIMIT warning
    p_goose = FlightPlan(
        name="N777", source_path="mem.xlsx", source_format="excel", campaign="NURTURE2027",
        waypoints=[
            Waypoint(0, 53.3192, -60.4258, utc_hours=11.0, local_hours=8.0, alt_kft=0.1, name="CYYR"),
            Waypoint(1, 65.0, -60.0, utc_hours=15.25, local_hours=12.25, alt_kft=40.0, name="MIDPT"),
            Waypoint(2, 53.3192, -60.4258, utc_hours=19.5, local_hours=16.5, alt_kft=0.1, name="CYYR"),
        ],
    )
    compute_legs(p_goose)
    rep3 = run_checks(p_goose, config=cfg, firs=[], airspaces=[])
    assert any(f.code == "FLIGHT_DURATION_BASE_LIMIT" and "Goose Bay" in f.message for f in rep3.findings)

    # 4. Mather (KMHR) 8.2 hr -> FLIGHT_DURATION_BASE_LIMIT warning
    p_mather = FlightPlan(
        name="N777", source_path="mem.xlsx", source_format="excel", campaign="ARCSIX",
        waypoints=[
            Waypoint(0, 38.5553, -121.2972, utc_hours=15.0, local_hours=7.0, alt_kft=0.1, name="KMHR"),
            Waypoint(1, 48.0, -125.0, utc_hours=19.1, local_hours=11.1, alt_kft=40.0, name="MIDPT"),
            Waypoint(2, 38.5553, -121.2972, utc_hours=23.2, local_hours=15.2, alt_kft=0.1, name="KMHR"),
        ],
    )
    compute_legs(p_mather)
    rep4 = run_checks(p_mather, config=cfg, firs=[], airspaces=[])
    assert any(f.code == "FLIGHT_DURATION_BASE_LIMIT" and "Mather" in f.message for f in rep4.findings)
