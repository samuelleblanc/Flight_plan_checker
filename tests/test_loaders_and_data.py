"""Tests for headless moving_lines bridge, Excel/KML loaders, and FAACIFP18 parser."""

from pathlib import Path

import pytest

from flightplan_checker.airspace import FAACIFPDatabase, load_canadian_airspaces, load_firs
from flightplan_checker.loaders import load_flight_plans
from flightplan_checker.movinglines_bridge import MovingLinesBridge
from flightplan_checker.sample_data import create_sample_flight_plans


def test_movinglines_bridge_headless():
    br = MovingLinesBridge()
    assert br.available, "Expected vendor_fp/movinglines to be discovered"
    assert br.map_utils is not None
    assert br.excel_interface is not None
    assert br.flightnav_utils is not None

    # Distance & bearing wrap map_utils
    d_nm = br.spherical_dist_nm(34.6294, -118.0846, 37.6188, -122.3754)
    assert 240.0 < d_nm < 290.0
    b = br.bearing_deg(34.6294, -118.0846, 37.6188, -122.3754)
    assert 300.0 < b < 325.0

    # ATC altitude snap wraps excel_interface.dict_position.atc_snap_alt
    assert br.atc_snap_alt_ft(24000, 90) in (23000, 25000)
    assert br.atc_snap_alt_ft(25000, 270) in (24000, 26000)

    # Platform profiles loaded from moving_lines platform.txt
    dc8 = br.match_platform("DC8 Flight path")
    assert dc8 is not None and dc8.platform == "dc8"
    assert dc8.atc_altitude_rule is True
    p3 = br.match_platform("P-3B")
    assert p3 is not None and p3.platform == "p3"


def test_excel_and_kml_loaders(tmp_path: Path):
    xlsx_p, kml_p = create_sample_flight_plans(tmp_path)

    xl_plans = load_flight_plans(xlsx_p)
    assert len(xl_plans) == 1
    xp = xl_plans[0]
    assert xp.source_format == "excel"
    assert xp.date_str == "2026-12-28"
    assert xp.campaign == "DEMO"
    assert len(xp.waypoints) == 8
    assert xp.waypoints[0].name == "KPMD"
    assert abs(xp.waypoints[0].effective_alt_ft - 2543.0) < 5.0
    assert xp.legs[0].dt_min == pytest.approx(12.0, abs=0.5)

    kml_plans = load_flight_plans(kml_p)
    assert len(kml_plans) == 1
    kp = kml_plans[0]
    assert kp.source_format == "kml"
    assert len(kp.waypoints) == 8
    # Verify moving_lines 10x altitude extrusion was properly undone
    assert abs(kp.waypoints[1].effective_alt_ft - 25000.0) < 100.0
    assert kp.waypoints[0].utc_hours == pytest.approx(15.0, abs=0.01)


def test_bundled_firs_canadian_and_faacifp():
    br = MovingLinesBridge()
    firs = load_firs(bridge=br)
    assert len(firs) > 100
    codes = {f.code for f in firs}
    assert "KZLA" in codes or "KZOA" in codes

    can = load_canadian_airspaces(bridge=br)
    assert len(can) > 10
    assert all(z.airspace_type in {"CYR", "CYD"} for z in can)

    cifp = FAACIFPDatabase(br.faacifp_path)
    cifp.load_fixes()
    assert "KPMD" in cifp.airports
    assert abs(cifp.airports["KPMD"].elevation_ft - 2543.0) < 5.0
    assert len(cifp.fixes) > 20000

    zones = cifp.load_airspaces(include_types={"R", "W", "P"})
    assert len(zones) > 50
    names = " ".join(z.name for z in zones)
    assert "2508" in names
