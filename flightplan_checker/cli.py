"""Command-line interface (`fpcheck`) for the Research Flight Plan Checker."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List, Optional

from .checks import CHECK_DESCRIPTIONS, run_checks
from .loaders import load_flight_plans
from .models import CheckConfig
from .movinglines_bridge import MovingLinesBridge
from .reporters import (
    export_annotated_excel,
    export_annotated_kml,
    format_terminal_summary,
    write_html_map_report,
    write_json_report,
    write_markdown_report,
)


def _build_config(args: argparse.Namespace) -> CheckConfig:
    enabled = [c.strip() for c in args.checks.split(",") if c.strip()] if args.checks else None
    disabled = [c.strip() for c in args.skip.split(",") if c.strip()] if args.skip else []
    force_alt = True if args.enforce_alt_rule else (False if args.no_alt_rule else None)
    prior_wps: List[str] = []
    if args.prior_waypoints:
        pw_path = Path(args.prior_waypoints)
        if pw_path.is_file():
            prior_wps = [tok.strip() for tok in pw_path.read_text(encoding="utf-8", errors="ignore").split() if tok.strip()]
        else:
            prior_wps = [w.strip() for w in args.prior_waypoints.split(",") if w.strip()]

    return CheckConfig(
        fir_wp_tolerance_nm=args.fir_tolerance_nm,
        use_faacifp=not args.no_faacifp,
        faacifp_path=args.faacifp,
        check_published_fixes=not args.no_faacifp,
        use_live_sua=args.live_sua,
        sua_cache_path=args.sua_cache,
        include_moa_alert=not args.no_moa,
        include_canadian=not args.no_canadian,
        local_airspace_paths=list(args.airspace_file or []),
        airspace_alt_buffer_ft=args.alt_buffer_ft,
        airspace_lateral_buffer_nm=args.lateral_buffer_nm,
        airport_alt_tolerance_ft=args.airport_alt_tol_ft,
        climb_buffer_min_target=args.climb_buffer_min,
        climb_buffer_max_target=args.climb_buffer_max,
        departure_alt_ft=args.dep_alt_ft,
        arrival_alt_ft=args.arr_alt_ft,
        platform_override=args.platform,
        enabled_checks=enabled,
        disabled_checks=disabled,
        force_atc_alt_rule=force_alt,
        canadian_min_alt_ft=args.canadian_min_alt_ft,
        nat_ops=args.nat_ops,
        max_leg_dist_nm=args.max_leg_dist_nm,
        check_coord_rounding=not args.no_coord_rounding,
        forbid_cardinal_h_prefix=not args.allow_cardinal_h_prefix,
        prior_waypoint_names=prior_wps,
        dropsonde_kmz_path=args.dropsonde_kmz,
        dropsonde_file=args.dropsonde_file,
        greenland_coast_buffer_nm=args.greenland_buffer_nm,
        max_flight_hours=args.max_flight_hours,
        warn_flight_hours=args.warn_flight_hours,
        max_flight_dist_nm=args.max_flight_dist_nm,
        movinglines_dir=args.movinglines_dir,
    )


def _add_check_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--sheet", help="Excel sheet name or KML folder/track name to check (default: all).")
    p.add_argument("--platform", help="Override aircraft platform profile (e.g. p3, dc8, er2, c130).")
    p.add_argument("--movinglines-dir", help="Path to samuelleblanc/fp movinglines directory.")
    p.add_argument("--fir-tolerance-nm", type=float, default=5.0, help="Max NM from FIR boundary for a named waypoint (default: 5.0).")
    p.add_argument("--faacifp", help="Path to custom FAACIFP18 ARINC 424 file.")
    p.add_argument("--no-faacifp", action="store_true", help="Disable FAACIFP18 fix/airport/airspace loading.")
    p.add_argument("--live-sua", action="store_true", help="Fetch live/scheduled FAA Special Use Airspace from sua.faa.gov WFS.")
    p.add_argument("--sua-cache", help="Optional JSON cache path for live FAA SUA WFS responses.")
    p.add_argument("--airspace-file", action="append", help="Additional local airspace file (.geojson, .kml, .kmz, .air). Repeatable.")
    p.add_argument("--no-moa", action="store_true", help="Skip MOA/Alert/Advisory airspaces (check R/W/P/CYR/CYD only).")
    p.add_argument("--no-canadian", action="store_true", help="Skip Canadian_classF_Airspaces.kmz.")
    p.add_argument("--alt-buffer-ft", type=float, default=0.0, help="Vertical safety buffer [ft] for airspace intersection checks.")
    p.add_argument("--lateral-buffer-nm", type=float, default=0.0, help="Lateral safety buffer [NM] for airspace intersection checks.")
    p.add_argument("--airport-alt-tol-ft", type=float, default=500.0, help="Tolerance [ft] for departure/arrival airport elevation match.")
    p.add_argument("--climb-buffer-min", type=float, default=20.0, help="Target min climb/descent waypoint buffer [min] (default: 20).")
    p.add_argument("--climb-buffer-max", type=float, default=30.0, help="Target max climb/descent waypoint buffer [min] (default: 30).")
    p.add_argument("--dep-alt-ft", type=float, help="Explicit departure airport elevation [ft MSL].")
    p.add_argument("--arr-alt-ft", type=float, help="Explicit arrival airport elevation [ft MSL].")
    p.add_argument("--enforce-alt-rule", action="store_true", help="Force ATC odd/even thousand-ft check regardless of platform.")
    p.add_argument("--no-alt-rule", action="store_true", help="Disable ATC odd/even thousand-ft check.")
    p.add_argument("--nat-ops", action="store_true", help="Enforce NAT operations FL430 minimum cruise altitude.")
    p.add_argument("--canadian-min-alt-ft", type=float, default=29000.0, help="Minimum cruise altitude in Canadian FIRs [ft] (default: 29000).")
    p.add_argument("--max-leg-dist-nm", type=float, default=450.0, help="Max leg distance before flagging ~1 hr spacing warning (default: 450).")
    p.add_argument("--no-coord-rounding", action="store_true", help="Skip whole-minute / 0.1-min coordinate rounding checks.")
    p.add_argument("--allow-cardinal-h-prefix", action="store_true", help="Allow numbered waypoint names starting with N, S, E, W, or H (e.g. N1002).")
    p.add_argument("--prior-waypoints", help="Comma-separated names or file of waypoint names used on prior flights.")
    p.add_argument("--dropsonde-kmz", help="Path to KMZ/KML with Canada no-drop line and village circles.")
    p.add_argument("--dropsonde-file", help="External dropsonde CSV/KML/KMZ file to check.")
    p.add_argument("--greenland-buffer-nm", type=float, default=15.0, help="Greenland coastal no-drop buffer [NM] (default: 15.0).")
    p.add_argument("--max-flight-hours", type=float, help="Maximum feasible flight duration [hr] (auto 12.0 hr for NURTURE).")
    p.add_argument("--warn-flight-hours", type=float, help="Flight duration warning threshold [hr] (auto 11.4 hr for NURTURE).")
    p.add_argument("--max-flight-dist-nm", type=float, help="Maximum feasible flight distance [NM].")
    p.add_argument("--checks", help="Comma-separated list of check IDs to run.")
    p.add_argument("--skip", help="Comma-separated list of check IDs to skip.")
    p.add_argument("--md", dest="md_out", help="Write Markdown report to this path.")
    p.add_argument("--json", dest="json_out", help="Write JSON report to this path.")
    p.add_argument("--html", dest="html_out", help="Write interactive HTML map report to this path.")
    p.add_argument("--xlsx-out", help="Write annotated Excel workbook (.xlsx) to this path.")
    p.add_argument("--kml-out", help="Write annotated KML/KMZ (.kml or .kmz) to this path.")
    p.add_argument("--propose", action="store_true", help="Generate a cleaned <name>_proposed.xlsx file fixing detected issues.")
    p.add_argument("--propose-out", help="Write proposed Excel workbook to this explicit path.")
    p.add_argument("-i", "--interactive", action="store_true", help="Run interactive Q&A wizard to customize proposed fixes (implies --propose).")
    p.add_argument("--out-dir", help="Write all reports (md, json, html, xlsx, kml) into this directory.")
    p.add_argument("-q", "--quiet", action="store_true", help="Hide INFO findings in terminal output.")


def _run_on_file(file_path: Path, args: argparse.Namespace) -> int:
    from .notebook_wizard import run_cli_qa
    from .proposer import export_proposed_excel, propose_flight_plan

    cfg = _build_config(args)
    bridge = MovingLinesBridge(movinglines_dir=cfg.movinglines_dir)
    plans = load_flight_plans(file_path, sheet=args.sheet, bridge=bridge)

    want_propose = bool(args.propose or args.propose_out or args.interactive)
    exit_code = 0
    for idx, plan in enumerate(plans):
        report = run_checks(plan, config=cfg, bridge=bridge)
        cfg.prior_waypoint_names.extend(w.name.strip() for w in plan.waypoints if w.name and w.name.strip())
        print(format_terminal_summary(report, verbose=not args.quiet))
        if report.error_count > 0:
            exit_code = 1

        stem = f"{file_path.stem}" if len(plans) == 1 else f"{file_path.stem}_{plan.name.replace(' ', '_')}"
        if args.out_dir:
            od = Path(args.out_dir)
            od.mkdir(parents=True, exist_ok=True)
            md_p = write_markdown_report(report, od / f"{stem}_report.md")
            js_p = write_json_report(report, od / f"{stem}_report.json")
            ht_p = write_html_map_report(report, od / f"{stem}_map.html")
            xl_p = export_annotated_excel(report, od / f"{stem}_checked.xlsx")
            km_p = export_annotated_kml(report, od / f"{stem}_checked.kml")
            print(f"Saved reports:\n  MD  : {md_p}\n  JSON: {js_p}\n  HTML: {ht_p}\n  XLSX: {xl_p}\n  KML : {km_p}")
            if want_propose:
                prop_path = Path(args.propose_out) if args.propose_out else (od / f"{stem}_proposed.xlsx")
                opts = run_cli_qa(plan, report, config=cfg) if args.interactive else None
                proposed, changes = propose_flight_plan(plan, report, config=cfg, bridge=bridge, options=opts)
                export_proposed_excel(proposed, changes, prop_path)
                if args.interactive:
                    after_rep = run_checks(proposed, config=cfg, bridge=bridge)
                    print(
                        f"  PROP: {prop_path} ({len(changes)} changes) | "
                        f"Errors: {report.error_count} -> {after_rep.error_count}, "
                        f"Warnings: {report.warning_count} -> {after_rep.warning_count}"
                    )
                else:
                    print(f"  PROP: {prop_path} ({len(changes)} changes)")
        else:
            suffix = "" if idx == 0 else f"_{idx + 1}"
            if args.md_out:
                p = Path(args.md_out)
                out = p if idx == 0 else p.with_stem(p.stem + suffix)
                print(f"Saved Markdown report: {write_markdown_report(report, out)}")
            if args.json_out:
                p = Path(args.json_out)
                out = p if idx == 0 else p.with_stem(p.stem + suffix)
                print(f"Saved JSON report: {write_json_report(report, out)}")
            if args.html_out:
                p = Path(args.html_out)
                out = p if idx == 0 else p.with_stem(p.stem + suffix)
                print(f"Saved HTML map report: {write_html_map_report(report, out)}")
            if args.xlsx_out:
                p = Path(args.xlsx_out)
                out = p if idx == 0 else p.with_stem(p.stem + suffix)
                print(f"Saved annotated Excel: {export_annotated_excel(report, out)}")
            if args.kml_out:
                p = Path(args.kml_out)
                out = p if idx == 0 else p.with_stem(p.stem + suffix)
                print(f"Saved annotated KML/KMZ: {export_annotated_kml(report, out)}")
            if want_propose:
                base_p = Path(args.propose_out) if args.propose_out else file_path.with_name(f"{stem}_proposed.xlsx")
                out = base_p if idx == 0 else base_p.with_stem(base_p.stem + suffix)
                opts = run_cli_qa(plan, report, config=cfg) if args.interactive else None
                proposed, changes = propose_flight_plan(plan, report, config=cfg, bridge=bridge, options=opts)
                export_proposed_excel(proposed, changes, out)
                if args.interactive:
                    after_rep = run_checks(proposed, config=cfg, bridge=bridge)
                    print(
                        f"Saved proposed Excel: {out} ({len(changes)} changes) | "
                        f"Errors: {report.error_count} -> {after_rep.error_count}, "
                        f"Warnings: {report.warning_count} -> {after_rep.warning_count}"
                    )
                else:
                    print(f"Saved proposed Excel: {out} ({len(changes)} changes)")

    return exit_code


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="fpcheck",
        description="Automated pilot, FAA, FIR, and airspace checker for moving_lines flight plans.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser("check", help="Check an Excel (.xlsx/.xlsm) or KML/KMZ flight plan.")
    p_check.add_argument("file", help="Path to flight plan file (.xlsx, .xlsm, .kml, .kmz).")
    _add_check_args(p_check)

    p_demo = sub.add_parser("demo", help="Generate sample moving_lines flight plans and run the checker.")
    p_demo.add_argument("--work-dir", default="./demo_output", help="Directory for sample plans and output reports.")
    _add_check_args(p_demo)

    sub.add_parser("list-checks", help="List available validation checks.")

    p_cron = sub.add_parser("cron-sync", help="Poll a Google Drive folder via rclone, check new/updated xlsx files, upload reports, and send emails.")
    p_cron.add_argument("--config", required=True, help="Path to cron_config.json.")
    p_cron.add_argument("--dry-run", action="store_true", help="List matching new/updated files without downloading or emailing.")
    p_cron.add_argument("--force", action="store_true", help="Re-check all matching files even if unchanged since last run.")

    args = parser.parse_args(argv)
    if args.command == "list-checks":
        print("Available validation checks:")
        for cid, desc in CHECK_DESCRIPTIONS.items():
            print(f"  {cid:<12} {desc}")
        return 0

    if args.command == "cron-sync":
        from .cron_sync import CronSyncConfig, run_cron_sync

        ccfg = CronSyncConfig.from_json_file(args.config)
        if args.dry_run:
            ccfg.dry_run = True
        if args.force:
            ccfg.force = True
        results = run_cron_sync(ccfg)
        if not results:
            print("No new or updated flight plans found.")
        else:
            for r in results:
                print(f"  [{r['status']}] {r['path']} -> {r.get('remote_report_dir', '')} "
                      f"(errors={r.get('errors', '-')}, warnings={r.get('warnings', '-')})")
        return 0

    if args.command == "demo":
        from .sample_data import create_sample_flight_plans

        wd = Path(args.work_dir)
        xlsx_p, _ = create_sample_flight_plans(wd)
        if not args.out_dir and not any([args.md_out, args.json_out, args.html_out, args.xlsx_out, args.kml_out]):
            args.out_dir = str(wd / "reports")
        return _run_on_file(xlsx_p, args)

    return _run_on_file(Path(args.file), args)


if __name__ == "__main__":
    sys.exit(main())
