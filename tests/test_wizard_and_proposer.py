"""Tests for interactive Q&A wizard, enhanced ProposalOptions, lateral detours, and Colab notebook validity."""

import ast
import json
from pathlib import Path

from shapely.geometry import Polygon

from flightplan_checker.checks import run_checks
from flightplan_checker.loaders import compute_legs
from flightplan_checker.models import (
    AirspaceZone,
    CheckConfig,
    FIRCrossing,
    FIRZone,
    FlightPlan,
    Severity,
    Waypoint,
)
from flightplan_checker.movinglines_bridge import MovingLinesBridge
from flightplan_checker.notebook_wizard import build_diagnostic_questions, run_cli_qa
from flightplan_checker.proposer import ProposalOptions, propose_flight_plan


def _make_plan(wps, name="GV Test", campaign="NURTURE", utc_offset=-5.0):
    plan = FlightPlan(
        name=name,
        source_path="mem.xlsx",
        source_format="excel",
        waypoints=wps,
        campaign=campaign,
        utc_offset_hours=utc_offset,
    )
    compute_legs(plan)
    return plan


def test_wizard_questions_and_cli_qa():
    zone = AirspaceZone(
        "W-105A",
        "W",
        Polygon([(-73.0, 38.0), (-72.0, 38.0), (-72.0, 39.0), (-73.0, 39.0), (-73.0, 38.0)]),
        lower_ft=0,
        upper_ft=50000,
        source="test",
    )
    fir_can = FIRZone(
        "CZUL",
        "Montreal",
        Polygon([(-78.0, 44.0), (-68.0, 44.0), (-68.0, 50.0), (-78.0, 50.0), (-78.0, 44.0)]),
    )
    plan = _make_plan([
        Waypoint(0, 38.51234, -75.01234, alt_kft=0.0, utc_hours=8.0, name="N2301"),
        Waypoint(1, 38.5, -70.0, alt_kft=25.0, utc_hours=8.5, name="SATPT"),
        Waypoint(2, 46.0, -72.0, alt_kft=25.0, utc_hours=9.5, name="XPT02"),
        Waypoint(3, 46.0, -75.0, alt_kft=25.0, utc_hours=10.2, name="XPT03"),
    ])
    cfg = CheckConfig(use_faacifp=False, include_canadian=False)
    rep = run_checks(plan, config=cfg, firs=[fir_can], airspaces=[zone])

    qs = build_diagnostic_questions(plan, rep, config=cfg)
    qids = [q["id"] for q in qs]
    assert "fix_forbidden_names" in qids
    assert "rename_prefix" in qids
    assert "rounding_mode" in qids
    assert "preserve_exact_waypoints" in qids
    assert "avoid_airspace::W-105A" in qids
    assert "fir_mode" in qids
    assert "enforce_canadian_fl290" in qids
    assert "shift_takeoff_for_curfew" in qids

    # Provide scripted answers matching each question prompt
    scripted = iter([
        "y",          # fix_forbidden_names
        "A",          # rename_prefix
        "2",          # rounding_mode -> whole_min
        "SATPT",      # preserve_exact_waypoints
        "y",          # avoid_airspace::W-105A
        "5.0",        # airspace_detour_buffer_nm
        "1",          # fir_mode -> snap_published
        "25",         # fir_snap_max_nm
        "",           # remaining prompts accept defaults
        "",
        "",
        "",
        "",
        "",
        "",
    ])
    opts = run_cli_qa(plan, rep, config=cfg, input_fn=lambda _p: next(scripted, ""))
    assert opts.fix_forbidden_names is True
    assert opts.rename_prefix == "A"
    assert opts.rounding_mode == "whole_min"
    assert opts.preserve_exact_waypoints == ["SATPT"]
    assert opts.avoid_airspace_names == ["W-105A"]
    assert opts.airspace_detour_buffer_nm == 5.0
    assert opts.fir_mode == "snap_published"
    assert opts.fir_snap_max_nm == 25.0


def test_proposer_prefix_rounding_preserve_and_fir_snap():
    br = MovingLinesBridge()
    plan = _make_plan([
        Waypoint(0, 38.5123, -75.0417, alt_kft=0.0, utc_hours=12.0, name="N2301"),
        Waypoint(1, 38.5123, -73.0417, alt_kft=30.0, utc_hours=13.0, name="EXACT"),
        Waypoint(2, 38.5000, -71.0000, alt_kft=30.0, utc_hours=14.0, name="ENDPT"),
    ])
    cfg = CheckConfig(use_faacifp=False, fir_wp_tolerance_nm=5.0)
    rep = run_checks(plan, config=cfg, firs=[], airspaces=[])
    # Inject an unresolved FIR crossing with a suggested published fix 18 NM away (< fir_snap_max_nm=25)
    rep.fir_crossings.append(
        FIRCrossing(
            leg_index=0,
            lat=38.51,
            lon=-74.0,
            from_fir="KZDC",
            to_fir="KZWY",
            direction="CROSS",
            has_named_waypoint=False,
            suggested_fix=("SIE", 38.50, -74.20, 18.0),
        )
    )

    opts = ProposalOptions(
        rename_prefix="A",
        rounding_mode="whole_min",
        preserve_exact_waypoints=["EXACT"],
        fir_mode="snap_published",
        fir_snap_max_nm=25.0,
    )
    proposed, changes = propose_flight_plan(plan, rep, config=cfg, bridge=br, options=opts)
    names = [w.name for w in proposed.waypoints]
    assert names[0] == "A2301"
    assert "ENDPT" in names
    assert "SIE" in names
    # WP0 (renamed A2301) rounded to whole minute
    assert abs((proposed.waypoints[0].lat * 60.0) - round(proposed.waypoints[0].lat * 60.0)) < 1e-6
    # EXACT preserved unrenamed and unrounded
    exact_wp = next(w for w in proposed.waypoints if w.name == "EXACT")
    assert abs(exact_wp.lat - 38.5123) < 1e-6
    assert abs(exact_wp.lon - (-73.0417)) < 1e-6
    assert any(c.action == "INSERTED_FIR" and c.wp_name == "SIE" for c in changes)


def test_proposer_lateral_detour_clears_airspace_error():
    br = MovingLinesBridge()
    zone = AirspaceZone(
        "R-DETOUR",
        "R",
        Polygon([(-75.5, 36.5), (-74.5, 36.5), (-74.5, 37.5), (-75.5, 37.5), (-75.5, 36.5)]),
        lower_ft=0,
        upper_ft=50000,
        source="test",
    )
    plan = _make_plan([
        Waypoint(0, 37.0, -76.5, alt_kft=31.0, utc_hours=12.0, name="START"),
        Waypoint(1, 37.0, -73.5, alt_kft=31.0, utc_hours=12.6, name="FINSH"),
    ])
    cfg = CheckConfig(use_faacifp=False, enabled_checks=["airspace"])
    before = run_checks(plan, config=cfg, firs=[], airspaces=[zone])
    assert before.error_count == 1

    opts = ProposalOptions(avoid_airspace_names=["R-DETOUR"], airspace_detour_buffer_nm=4.0)
    proposed, changes = propose_flight_plan(plan, before, config=cfg, bridge=br, options=opts)
    after = run_checks(proposed, config=cfg, firs=[], airspaces=[zone])
    assert after.error_count == 0
    assert any(c.action == "INSERTED_DETOUR" for c in changes)


def test_proposer_canadian_fl290_nat_fl430_and_climb_descent_buffers():
    br = MovingLinesBridge()
    can_fir = FIRZone(
        "CZQM",
        "Moncton",
        Polygon([(-70.0, 42.0), (-60.0, 42.0), (-60.0, 48.0), (-70.0, 48.0), (-70.0, 42.0)]),
    )
    nat_fir = FIRZone(
        "CZQX",
        "Gander Oceanic",
        Polygon([(-60.0, 42.0), (-45.0, 42.0), (-45.0, 50.0), (-60.0, 50.0), (-60.0, 42.0)]),
    )
    # Rapid climb to 25 kft in 5 min (20 NM), level cruise in CZQM, then CZQX, then rapid descent
    plan = _make_plan([
        Waypoint(0, 45.0, -69.5, alt_kft=0.0, utc_hours=12.0, name="DEP01"),
        Waypoint(1, 45.0, -69.0, alt_kft=25.0, utc_hours=12.08, name="CLB01"),
        Waypoint(2, 45.0, -62.0, alt_kft=25.0, utc_hours=13.0, name="CAN01"),
        Waypoint(3, 45.0, -52.0, alt_kft=25.0, utc_hours=14.1, name="NAT01"),
        Waypoint(4, 45.0, -51.6, alt_kft=0.0, utc_hours=14.18, name="ARR01"),
    ], name="GV Test")
    cfg = CheckConfig(use_faacifp=False, enabled_checks=["altitude", "airport"], nat_ops=True)
    before = run_checks(plan, config=cfg, firs=[can_fir, nat_fir], airspaces=[])
    assert any(f.code == "CANADIAN_ADSB_MIN_ALT" for f in before.findings)
    assert any(f.code == "NAT_ALT_BELOW_FL430" for f in before.findings)
    assert any(f.code == "CLIMB_BUFFER_TOO_SHORT" for f in before.findings)
    assert any(f.code == "DESCENT_BUFFER_TOO_SHORT" for f in before.findings)

    opts = ProposalOptions(
        enforce_canadian_fl290=True,
        enforce_nat_fl430=True,
        fix_climb_descent_buffers=True,
        target_climb_buffer_min=23.0,
        snap_hemispheric_alt=True,
        fir_mode="none",
    )
    proposed, changes = propose_flight_plan(plan, before, config=cfg, bridge=br, options=opts)
    after = run_checks(proposed, config=cfg, firs=[can_fir, nat_fir], airspaces=[])
    assert not any(f.code == "CANADIAN_ADSB_MIN_ALT" for f in after.findings)
    assert not any(f.code == "NAT_ALT_BELOW_FL430" for f in after.findings)
    assert not any(f.code == "CLIMB_BUFFER_TOO_SHORT" for f in after.findings)
    assert not any(f.code == "DESCENT_BUFFER_TOO_SHORT" for f in after.findings)
    assert any(c.action in {"INSERTED_TOC", "ALTITUDE_SNAPPED"} for c in changes)
    assert any(c.action in {"INSERTED_TOD", "ALTITUDE_SNAPPED"} for c in changes)


def test_colab_notebook_json_and_syntax():
    nb_path = Path(__file__).resolve().parent.parent / "notebooks" / "Flight_Plan_Checker_Colab.ipynb"
    data = json.loads(nb_path.read_text(encoding="utf-8"))
    assert data["nbformat"] == 4
    assert len(data["cells"]) == 6
    assert any("launch_notebook_wizard" in "".join(c["source"]) for c in data["cells"] if c["cell_type"] == "code")
    for idx, cell in enumerate(data["cells"]):
        if cell["cell_type"] == "code":
            lines = []
            for line in "".join(cell["source"]).splitlines():
                if line.lstrip().startswith("!"):
                    indent = line[: len(line) - len(line.lstrip())]
                    lines.append(f"{indent}pass")
                else:
                    lines.append(line)
            ast.parse("\n".join(lines), filename=f"cell_{idx}.py")
