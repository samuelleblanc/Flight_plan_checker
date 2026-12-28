"""End-to-end tests for CLI, sample flight plans, and all report exporters."""

import json
import zipfile
from pathlib import Path

import openpyxl

from flightplan_checker.cli import main as cli_main
from flightplan_checker.sample_data import create_sample_flight_plans


def test_cli_demo_and_all_outputs(tmp_path: Path):
    work_dir = tmp_path / "demo"
    rc = cli_main(["demo", "--work-dir", str(work_dir)])
    # Sample plan intentionally has errors -> non-zero exit code
    assert rc == 1

    rep_dir = work_dir / "reports"
    md_p = rep_dir / "sample_dc8_flightplan_report.md"
    js_p = rep_dir / "sample_dc8_flightplan_report.json"
    ht_p = rep_dir / "sample_dc8_flightplan_map.html"
    xl_p = rep_dir / "sample_dc8_flightplan_checked.xlsx"
    km_p = rep_dir / "sample_dc8_flightplan_checked.kml"

    for p in (md_p, js_p, ht_p, xl_p, km_p):
        assert p.is_file() and p.stat().st_size > 200, f"Missing or empty report: {p}"

    data = json.loads(js_p.read_text(encoding="utf-8"))
    assert data["status"] == "FAIL"
    assert data["summary"]["errors"] >= 1
    assert data["summary"]["fir_crossings"] >= 1
    assert data["summary"]["intersected_airspaces"] >= 1

    html_txt = ht_p.read_text(encoding="utf-8")
    assert "leaflet" in html_txt.lower()
    assert "FIR Boundaries" in html_txt

    wb = openpyxl.load_workbook(xl_p)
    assert "Audit_Summary" in wb.sheetnames
    assert "FIR_Crossings" in wb.sheetnames
    wb.close()

    kml_txt = km_p.read_text(encoding="utf-8")
    assert "Flagged Issues" in kml_txt
    assert "FIR Crossings" in kml_txt


def test_cli_kml_input_and_kmz_export(tmp_path: Path):
    _, kml_in = create_sample_flight_plans(tmp_path)
    kmz_out = tmp_path / "out.kmz"
    xlsx_out = tmp_path / "out.xlsx"
    rc = cli_main([
        "check",
        str(kml_in),
        "--kmz-out" if False else "--kml-out",
        str(kmz_out),
        "--xlsx-out",
        str(xlsx_out),
        "--quiet",
    ])
    assert rc == 1
    assert kmz_out.is_file()
    with zipfile.ZipFile(kmz_out) as zf:
        assert "doc.kml" in zf.namelist()
    assert xlsx_out.is_file()


def test_cli_propose_reduces_issues(tmp_path: Path):
    xlsx_in, _ = create_sample_flight_plans(tmp_path)
    prop_out = tmp_path / "sample_proposed.xlsx"
    cli_main(["check", str(xlsx_in), "--propose-out", str(prop_out), "--quiet"])
    assert prop_out.is_file()
    wb = openpyxl.load_workbook(prop_out)
    assert "Proposed_Changes" in wb.sheetnames
    wb.close()

    from flightplan_checker.checks import run_checks
    from flightplan_checker.loaders import load_flight_plans

    orig_plan = load_flight_plans(xlsx_in)[0]
    prop_plan = load_flight_plans(prop_out)[0]
    orig_rep = run_checks(orig_plan)
    prop_rep = run_checks(prop_plan)
    assert (prop_rep.error_count + prop_rep.warning_count) < (orig_rep.error_count + orig_rep.warning_count)
