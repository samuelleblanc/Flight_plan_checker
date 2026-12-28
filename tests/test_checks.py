"""Tests for FIR, airspace, ATC altitude, waypoint, physics, and airport checks."""

import json
from pathlib import Path

from shapely.geometry import Polygon

from flightplan_checker.airspace.local_airspace_loader import load_local_airspaces
from flightplan_checker.checks import run_checks
from flightplan_checker.checks.fir_check import run_fir_check
from flightplan_checker.loaders import compute_legs
from flightplan_checker.models import (
    AirspaceZone,
    CheckConfig,
    FIRZone,
    FlightPlan,
    Severity,
    Waypoint,
)
from flightplan_checker.movinglines_bridge import MovingLinesBridge


def _make_plan(wps, name="DC8 Test"):
    plan = FlightPlan(name=name, source_path="mem.xlsx", source_format="excel", waypoints=wps)
    compute_legs(plan)
    return plan


def test_fir_crossing_missing_and_unnamed_and_named():
    br = MovingLinesBridge()
    firs = [
        FIRZone("KZLA", "Los Angeles", Polygon([(-120, 30), (-115, 30), (-115, 40), (-120, 40), (-120, 30)])),
        FIRZone("KZOA", "Oakland", Polygon([(-125, 30), (-120, 30), (-120, 40), (-125, 40), (-125, 30)])),
    ]
    cfg = CheckConfig(fir_wp_tolerance_nm=5.0, use_faacifp=False)

    # Case 1: no waypoint at lon=-120
    p1 = _make_plan([
        Waypoint(0, 35.0, -118.0, name="KPMD"),
        Waypoint(1, 35.0, -122.0, name="OFFSH"),
    ])
    findings, crossings, _ = run_fir_check(p1, cfg, firs, br)
    assert len(crossings) == 1
    assert not crossings[0].has_named_waypoint
    assert any(f.code == "FIR_MISSING_WAYPOINT" and f.severity == Severity.WARNING for f in findings)

    # Case 2: generic auto-name at boundary
    p2 = _make_plan([
        Waypoint(0, 35.0, -118.0, name="KPMD"),
        Waypoint(1, 35.0, -120.0, name="P1502"),
        Waypoint(2, 35.0, -122.0, name="OFFSH"),
    ])
    findings, crossings, _ = run_fir_check(p2, cfg, firs, br)
    assert any(f.code == "FIR_UNNAMED_WAYPOINT" for f in findings)

    # Case 3: proper named fix at boundary
    p3 = _make_plan([
        Waypoint(0, 35.0, -118.0, name="KPMD"),
        Waypoint(1, 35.0, -120.0, name="BURGL"),
        Waypoint(2, 35.0, -122.0, name="OFFSH"),
    ])
    findings, crossings, _ = run_fir_check(p3, cfg, firs, br)
    assert crossings[0].has_named_waypoint
    assert any(f.code == "FIR_CROSSING_OK" for f in findings)


def test_airspace_altitude_filtering_and_local_loader(tmp_path: Path):
    zone_poly = Polygon([(-119, 34), (-117, 34), (-117, 36), (-119, 36), (-119, 34)])
    restricted = AirspaceZone("R-TEST", "R", zone_poly, lower_ft=10000, upper_ft=20000, source="test")
    warning = AirspaceZone("W-TEST", "W", zone_poly, lower_ft=0, upper_ft=40000, source="test")

    # Above R-TEST (25,000 ft) -> only W-TEST should trigger
    plan_hi = _make_plan([
        Waypoint(0, 35.0, -120.0, alt_kft=25.0, name="START"),
        Waypoint(1, 35.0, -116.0, alt_kft=25.0, name="ENDPT"),
    ])
    cfg = CheckConfig(enabled_checks=["airspace"], use_faacifp=False)
    rep = run_checks(plan_hi, config=cfg, firs=[], airspaces=[restricted, warning])
    codes = {f.details.get("airspace_name") for f in rep.findings}
    assert "W-TEST" in codes
    assert "R-TEST" not in codes

    # Through R-TEST (15,000 ft) -> both trigger as ERROR
    plan_mid = _make_plan([
        Waypoint(0, 35.0, -120.0, alt_kft=15.0, name="START"),
        Waypoint(1, 35.0, -116.0, alt_kft=15.0, name="ENDPT"),
    ])
    rep2 = run_checks(plan_mid, config=cfg, firs=[], airspaces=[restricted, warning])
    assert rep2.error_count == 2

    # Local GeoJSON & OpenAir loader check
    gj = tmp_path / "custom.geojson"
    gj.write_text(json.dumps({
        "type": "FeatureCollection",
        "features": [{
            "type": "Feature",
            "properties": {"name": "R-9999", "type": "R", "floor": "SFC", "ceiling": "FL180"},
            "geometry": {"type": "Polygon", "coordinates": [[[-119, 34], [-117, 34], [-117, 36], [-119, 36], [-119, 34]]]},
        }],
    }))
    loaded_gj = load_local_airspaces(gj)
    assert len(loaded_gj) == 1 and loaded_gj[0].upper_ft == 18000.0

    oa = tmp_path / "custom.air"
    oa.write_text(
        "AC R\nAN R-5555 TEST\nAL GND\nAH 12000FT MSL\n"
        "V X=35:00:00 N 118:00:00 W\nDC 15\n"
    )
    loaded_oa = load_local_airspaces(oa)
    assert len(loaded_oa) == 1 and loaded_oa[0].airspace_type == "R" and loaded_oa[0].upper_ft == 12000.0


def test_nav_physics_altitude_and_airport_checks():
    # Intentionally flawed plan:
    # - Starts at airborne 10,000 ft (override dep/arr = 100 ft)
    # - Climbs to 25,000 ft in only 8 min (too short climb buffer!)
    # - Flies westbound at 25,000 ft (odd! should be even)
    # - Has backwards UTC time on leg 3
    # - Has overly long waypoint name
    # - Reuses duplicate name at distant location
    wps = [
        Waypoint(0, 35.0, -118.0, utc_hours=12.00, alt_kft=10.0, name="KTEST"),
        Waypoint(1, 35.0, -118.8, utc_hours=12.13, alt_kft=25.0, name="TOOLONGNAME"),
        Waypoint(2, 35.0, -121.0, utc_hours=12.60, alt_kft=25.0, name="FIXAA"),
        Waypoint(3, 35.0, -122.0, utc_hours=12.40, alt_kft=25.0, name="FIXAA"),
        Waypoint(4, 35.0, -122.5, utc_hours=12.50, alt_kft=0.1, name="KDEST"),
    ]
    plan = _make_plan(wps, name="DC8 Test")
    cfg = CheckConfig(
        enabled_checks=["waypoints", "altitude", "physics", "airport"],
        use_faacifp=False,
        departure_alt_ft=100.0,
        arrival_alt_ft=100.0,
        force_atc_alt_rule=True,
    )
    rep = run_checks(plan, config=cfg, firs=[], airspaces=[])
    codes = {f.code for f in rep.findings}
    assert "DEPARTURE_ALT_MISMATCH" in codes
    assert "CLIMB_BUFFER_TOO_SHORT" in codes
    assert "DESCENT_BUFFER_TOO_SHORT" in codes
    assert "ALT_HEMISPHERIC_RULE" in codes
    assert "TIME_NON_MONOTONIC" in codes
    assert "WP_NAME_TOO_LONG" in codes
    assert "WP_DUPLICATE_NAME" in codes
