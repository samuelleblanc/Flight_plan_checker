"""Interactive Q&A wizard for guided flight plan fixes (Google Colab / Jupyter & CLI)."""

from __future__ import annotations

import html
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .checks import run_checks
from .models import CheckConfig, CheckReport, FlightPlan
from .movinglines_bridge import MovingLinesBridge
from .proposer import ProposalOptions, ProposedChange, export_proposed_excel, propose_flight_plan
from .reporters import export_annotated_kml, write_html_map_report, write_markdown_report


def build_diagnostic_questions(
    plan: FlightPlan,
    report: CheckReport,
    config: Optional[CheckConfig] = None,
) -> List[Dict[str, Any]]:
    """Build a list of targeted Q&A prompts matching only the issues found in ``report``."""
    cfg = config or CheckConfig()
    codes = {f.code for f in report.findings}
    questions: List[Dict[str, Any]] = []

    # 1. Airport elevations
    if codes & {"DEPARTURE_ALT_MISMATCH", "DEPARTURE_ALT_MISSING", "ARRIVAL_ALT_MISMATCH", "ARRIVAL_ALT_MISSING"}:
        questions.append({
            "id": "fix_airport_elevations",
            "category": "Airports",
            "title": "Airport field elevations",
            "prompt": "Set departure/arrival waypoint altitudes to field elevation (FAACIFP18 / config override)?",
            "type": "bool",
            "default": True,
        })

    # 2. Waypoint naming
    if "WP_FORBIDDEN_INITIAL_LETTER" in codes:
        questions.append({
            "id": "fix_forbidden_names",
            "category": "Naming & Coordinates",
            "title": "Forbidden N/S/E/W/H numbered waypoints",
            "prompt": "Rename numbered custom waypoints that start with N, S, E, W, or H (e.g. N1002)?",
            "type": "bool",
            "default": True,
        })
        questions.append({
            "id": "rename_prefix",
            "category": "Naming & Coordinates",
            "title": "Replacement prefix",
            "prompt": "Prefix letter(s) to use when renaming forbidden numbered waypoints (avoid N/S/E/W/H):",
            "type": "text",
            "default": "X",
        })

    if "WP_ALIAS_FOR_PUBLISHED_FIX" in codes:
        questions.append({
            "id": "replace_published_aliases",
            "category": "Naming & Coordinates",
            "title": "Published ATC fix aliases",
            "prompt": "Replace custom alias names sitting on published ATC fixes with the official identifier?",
            "type": "bool",
            "default": True,
        })

    # 3. Coordinate rounding
    if codes & {"WP_COORD_NOT_TENTH_MIN", "WP_COORD_NOT_WHOLE_MINUTE"}:
        questions.append({
            "id": "rounding_mode",
            "category": "Naming & Coordinates",
            "title": "Coordinate rounding",
            "prompt": "How should custom (non-published) waypoint coordinates be rounded?",
            "type": "choice",
            "options": [
                ("tenth_min", "Nearest 0.1 arcminute (DDD MM.M)"),
                ("whole_min", "Nearest whole arcminute (DDD MM)"),
                ("none", "Keep exact coordinates"),
            ],
            "default": "tenth_min",
        })
        questions.append({
            "id": "preserve_exact_waypoints",
            "category": "Naming & Coordinates",
            "title": "Exact waypoints to preserve",
            "prompt": "Comma-separated waypoint names to keep unrounded (e.g. satellite underflights):",
            "type": "text",
            "default": "",
        })

    # 4. Intersected airspaces (per-zone lateral detour opt-in)
    seen_airspaces: set[str] = set()
    sorted_zones = sorted(
        report.intersected_airspaces,
        key=lambda z: (0 if (z.is_hard_hazard or z.is_warning_or_danger) else 1, z.name),
    )
    added_any_airspace = False
    for z in sorted_zones:
        if z.name in seen_airspaces:
            continue
        seen_airspaces.add(z.name)
        added_any_airspace = True
        questions.append({
            "id": f"avoid_airspace::{z.name}",
            "category": "Airspace Detours",
            "title": f"Avoid {z.name}",
            "prompt": (
                f"Route laterally around {z.airspace_type} airspace '{z.name}' "
                f"({z.altitude_summary()})? Leave unchecked if ATC clearance / cold schedule applies."
            ),
            "type": "bool",
            "default": False,
        })
    if added_any_airspace:
        questions.append({
            "id": "airspace_detour_buffer_nm",
            "category": "Airspace Detours",
            "title": "Airspace detour buffer [NM]",
            "prompt": "Lateral clearance buffer around avoided airspaces (NM):",
            "type": "float",
            "default": 4.0,
        })

    # 5. FIR boundary crossings
    unresolved_firs = [c for c in report.fir_crossings if not c.has_named_waypoint]
    if unresolved_firs:
        questions.append({
            "id": "fir_mode",
            "category": "FIR Crossings",
            "title": f"Unresolved FIR crossings ({len(unresolved_firs)})",
            "prompt": "How should missing/unnamed FIR boundary crossing waypoints be handled?",
            "type": "choice",
            "options": [
                ("snap_published", "Snap to nearest published FAACIFP18 fix (within max NM)"),
                ("insert", "Insert F01/F02 at exact crossing (snap only within FIR tolerance)"),
                ("none", "Leave FIR crossings unchanged"),
            ],
            "default": "insert",
        })
        questions.append({
            "id": "fir_snap_max_nm",
            "category": "FIR Crossings",
            "title": "FIR fix snap radius [NM]",
            "prompt": "Max distance (NM) to snap an FIR crossing to a published fix (for snap mode):",
            "type": "float",
            "default": 25.0,
        })

    # 6. Long legs (~1 hr / 450 NM)
    if "LEG_TOO_LONG" in codes:
        questions.append({
            "id": "split_long_legs",
            "category": "Routing & Buffers",
            "title": "Split long legs",
            "prompt": f"Insert great-circle intermediate waypoints along legs longer than {cfg.max_leg_dist_nm:.0f} NM?",
            "type": "bool",
            "default": True,
        })
        questions.append({
            "id": "max_leg_dist_nm",
            "category": "Routing & Buffers",
            "title": "Max leg distance [NM]",
            "prompt": "Maximum leg length before splitting (NM):",
            "type": "float",
            "default": float(cfg.max_leg_dist_nm),
        })

    # 7. Climb / descent 20-30 min TOC/TOD buffers
    if codes & {"CLIMB_BUFFER_TOO_SHORT", "CLIMB_BUFFER_MARGINAL", "DESCENT_BUFFER_TOO_SHORT", "DESCENT_BUFFER_MARGINAL"}:
        questions.append({
            "id": "fix_climb_descent_buffers",
            "category": "Routing & Buffers",
            "title": "Climb / descent TOC & TOD buffers",
            "prompt": "Adjust/insert TOC and TOD waypoints to provide a ~20-30 min climb/descent buffer?",
            "type": "bool",
            "default": True,
        })
        questions.append({
            "id": "target_climb_buffer_min",
            "category": "Routing & Buffers",
            "title": "Target climb/descent buffer [min]",
            "prompt": "Target minutes from airport to TOC / from TOD to airport:",
            "type": "float",
            "default": 23.0,
        })

    # 8. Cruise altitudes (Canadian FL290, NAT FL430, hemispheric odd/even)
    if "CANADIAN_ADSB_MIN_ALT" in codes:
        questions.append({
            "id": "enforce_canadian_fl290",
            "category": "Altitudes",
            "title": "Canadian ADS-B FL290 minimum",
            "prompt": f"Raise Canadian FIR cruise legs to at least FL{int(cfg.canadian_min_alt_ft // 100)}?",
            "type": "bool",
            "default": True,
        })

    if "NAT_ALT_BELOW_FL430" in codes:
        plat_max = report.platform.max_alt_ft if (report.platform and report.platform.max_alt_ft) else None
        can_reach_fl430 = plat_max is None or plat_max >= cfg.nat_min_alt_ft - 250.0
        note = "" if can_reach_fl430 else f" (Warning: aircraft ceiling is ~{plat_max:.0f} ft)"
        questions.append({
            "id": "enforce_nat_fl430",
            "category": "Altitudes",
            "title": "NAT FL430 cruise altitude",
            "prompt": f"Raise North Atlantic (NAT) cruise legs to FL{int(cfg.nat_min_alt_ft // 100)}+{note}?",
            "type": "bool",
            "default": can_reach_fl430,
        })

    if "ALT_HEMISPHERIC_RULE" in codes:
        questions.append({
            "id": "snap_hemispheric_alt",
            "category": "Altitudes",
            "title": "ATC odd/even altitude rule",
            "prompt": "Snap level cruise altitudes to the hemispheric odd/even thousand-ft rule?",
            "type": "bool",
            "default": True,
        })

    # 9. Early takeoff curfew
    if "TAKEOFF_BEFORE_CURFEW" in codes:
        questions.append({
            "id": "shift_takeoff_for_curfew",
            "category": "Schedule",
            "title": "Early takeoff curfew",
            "prompt": f"Shift takeoff forward to {cfg.earliest_takeoff_local_hour:02.0f}:00 local time?",
            "type": "bool",
            "default": False,
        })

    return questions


def answers_to_proposal_options(answers: Dict[str, Any]) -> ProposalOptions:
    """Convert raw wizard answers dictionary into a ``ProposalOptions`` instance."""
    avoid_airspaces = [
        k.split("::", 1)[1]
        for k, v in answers.items()
        if k.startswith("avoid_airspace::") and bool(v)
    ]
    raw_preserve = answers.get("preserve_exact_waypoints", "")
    if isinstance(raw_preserve, str):
        preserve = [tok.strip().upper() for tok in raw_preserve.split(",") if tok.strip()]
    else:
        preserve = [str(tok).strip().upper() for tok in (raw_preserve or []) if str(tok).strip()]

    snap_hemi = answers.get("snap_hemispheric_alt", None)
    if snap_hemi is not None:
        snap_hemi = bool(snap_hemi)

    max_leg_raw = answers.get("max_leg_dist_nm")
    max_leg_val = float(max_leg_raw) if max_leg_raw not in (None, "") else None

    return ProposalOptions(
        fix_airport_elevations=bool(answers.get("fix_airport_elevations", True)),
        fix_forbidden_names=bool(answers.get("fix_forbidden_names", True)),
        rename_prefix=str(answers.get("rename_prefix", "X") or "X").strip(),
        replace_published_aliases=bool(answers.get("replace_published_aliases", True)),
        rounding_mode=str(answers.get("rounding_mode", "tenth_min") or "tenth_min"),
        preserve_exact_waypoints=preserve,
        avoid_airspace_names=avoid_airspaces,
        airspace_detour_buffer_nm=float(answers.get("airspace_detour_buffer_nm", 4.0) or 4.0),
        fir_mode=str(answers.get("fir_mode", "insert") or "insert"),
        fir_snap_max_nm=float(answers.get("fir_snap_max_nm", 25.0) or 25.0),
        split_long_legs=bool(answers.get("split_long_legs", True)),
        max_leg_dist_nm=max_leg_val,
        fix_climb_descent_buffers=bool(answers.get("fix_climb_descent_buffers", False)),
        target_climb_buffer_min=float(answers.get("target_climb_buffer_min", 23.0) or 23.0),
        enforce_canadian_fl290=bool(answers.get("enforce_canadian_fl290", True)),
        enforce_nat_fl430=bool(answers.get("enforce_nat_fl430", False)),
        snap_hemispheric_alt=snap_hemi,
        shift_takeoff_for_curfew=bool(answers.get("shift_takeoff_for_curfew", False)),
    )


def run_cli_qa(
    plan: FlightPlan,
    report: CheckReport,
    config: Optional[CheckConfig] = None,
    input_fn: Callable[[str], str] = input,
) -> ProposalOptions:
    """Interactively ask diagnostic questions in the terminal and return ``ProposalOptions``."""
    questions = build_diagnostic_questions(plan, report, config=config)
    if not questions:
        print("No fixable issues detected — using default proposal options.")
        return ProposalOptions()

    print(f"\n=== Guided Fix Wizard: {plan.name} ({report.error_count} errors, {report.warning_count} warnings) ===")
    print("Press Enter to accept the default value in [brackets].\n")

    answers: Dict[str, Any] = {}
    last_cat = ""
    for q in questions:
        cat = q.get("category", "")
        if cat and cat != last_cat:
            print(f"[{cat}]")
            last_cat = cat

        qtype = q["type"]
        default = q["default"]
        prompt_txt = q["prompt"]

        if qtype == "bool":
            def_str = "Y/n" if default else "y/N"
            raw = (input_fn(f"  {prompt_txt} [{def_str}]: ") or "").strip().lower()
            if not raw:
                answers[q["id"]] = bool(default)
            elif raw in {"y", "yes", "true", "1"}:
                answers[q["id"]] = True
            elif raw in {"n", "no", "false", "0"}:
                answers[q["id"]] = False
            else:
                answers[q["id"]] = bool(default)
        elif qtype == "choice":
            opts = q["options"]
            print(f"  {prompt_txt}")
            def_idx = 1
            for idx, (val, lbl) in enumerate(opts, start=1):
                mark = " (default)" if val == default else ""
                if val == default:
                    def_idx = idx
                print(f"    {idx}) {lbl}{mark}")
            raw = (input_fn(f"  Choose [1-{len(opts)}, default {def_idx}]: ") or "").strip()
            if not raw:
                answers[q["id"]] = default
            elif raw.isdigit() and 1 <= int(raw) <= len(opts):
                answers[q["id"]] = opts[int(raw) - 1][0]
            else:
                matched = next((val for val, _ in opts if val.lower() == raw.lower()), default)
                answers[q["id"]] = matched
        elif qtype == "float":
            raw = (input_fn(f"  {prompt_txt} [{default}]: ") or "").strip()
            if not raw:
                answers[q["id"]] = float(default)
            else:
                try:
                    answers[q["id"]] = float(raw)
                except ValueError:
                    answers[q["id"]] = float(default)
        else:
            raw = (input_fn(f"  {prompt_txt} [{default}]: ") or "").strip()
            answers[q["id"]] = raw if raw else default

    print()
    return answers_to_proposal_options(answers)


def _apply_and_export(
    plan: FlightPlan,
    report: CheckReport,
    opts: ProposalOptions,
    cfg: CheckConfig,
    br: MovingLinesBridge,
    out_dir: Path,
    stem: str,
    generated_outputs: Optional[List[Path]] = None,
) -> tuple[FlightPlan, CheckReport, List[ProposedChange], Dict[str, Path]]:
    out_dir.mkdir(parents=True, exist_ok=True)
    proposed, changes = propose_flight_plan(plan, report, config=cfg, bridge=br, options=opts)
    new_report = run_checks(proposed, config=cfg, bridge=br)

    prop_xlsx = export_proposed_excel(proposed, changes, out_dir / f"{stem}_proposed.xlsx")
    prop_kml = export_annotated_kml(new_report, out_dir / f"{stem}_proposed_checked.kml")
    prop_md = write_markdown_report(new_report, out_dir / f"{stem}_proposed_report.md")
    prop_html = write_html_map_report(new_report, out_dir / f"{stem}_proposed_map.html")

    paths = {
        "xlsx": prop_xlsx,
        "kml": prop_kml,
        "md": prop_md,
        "html": prop_html,
    }
    if generated_outputs is not None:
        existing = {Path(p).resolve() for p in generated_outputs}
        for p in paths.values():
            if p.resolve() not in existing:
                generated_outputs.append(p)
                existing.add(p.resolve())
    return proposed, new_report, changes, paths


def _render_comparison_html(
    before: CheckReport,
    after: CheckReport,
    changes: List[ProposedChange],
    paths: Dict[str, Path],
) -> str:
    err_delta = after.error_count - before.error_count
    warn_delta = after.warning_count - before.warning_count
    err_color = "#15803d" if after.error_count < before.error_count else ("#b91c1c" if after.error_count > before.error_count else "#334155")
    warn_color = "#15803d" if after.warning_count < before.warning_count else ("#b45309" if after.warning_count > before.warning_count else "#334155")

    rows = "\n".join(
        f"<tr><td><code>{html.escape(c.wp_name)}</code></td>"
        f"<td><b>{html.escape(c.action)}</b></td>"
        f"<td>{html.escape(c.detail)}</td></tr>"
        for c in changes
    ) or "<tr><td colspan='3'>No modifications needed.</td></tr>"

    file_list = " · ".join(f"<code>{html.escape(p.name)}</code>" for p in paths.values())
    return (
        f"<div style='border:1px solid #cbd5e1;border-radius:8px;padding:12px 16px;background:#f8fafc;font-family:sans-serif;margin:8px 0;'>"
        f"<div style='font-size:15px;font-weight:700;color:#0f172a;margin-bottom:6px;'>"
        f"Proposed Plan Comparison — {html.escape(after.flight_plan.name)}</div>"
        f"<div style='display:flex;gap:24px;font-size:14px;margin-bottom:8px;'>"
        f"<span><b>Errors:</b> {before.error_count} → <span style='color:{err_color};font-weight:700;'>{after.error_count}</span> ({err_delta:+d})</span>"
        f"<span><b>Warnings:</b> {before.warning_count} → <span style='color:{warn_color};font-weight:700;'>{after.warning_count}</span> ({warn_delta:+d})</span>"
        f"<span><b>Changes:</b> {len(changes)}</span>"
        f"</div>"
        f"<div style='font-size:12px;color:#475569;margin-bottom:8px;'>Saved: {file_list}</div>"
        f"<details><summary style='cursor:pointer;font-weight:600;color:#1e293b;'>View Proposed_Changes ({len(changes)} items)</summary>"
        f"<table style='width:100%;border-collapse:collapse;font-size:12px;margin-top:6px;'>"
        f"<thead><tr style='background:#e2e8f0;text-align:left;'><th>WP</th><th>Action</th><th>Detail</th></tr></thead>"
        f"<tbody>{rows}</tbody></table></details>"
        f"</div>"
    )


def launch_notebook_wizard(
    plan: FlightPlan,
    report: CheckReport,
    config: Optional[CheckConfig] = None,
    bridge: Optional[MovingLinesBridge] = None,
    out_dir: str | Path = "./audit_reports",
    stem: Optional[str] = None,
    generated_outputs: Optional[List[Path]] = None,
):
    """Launch an interactive ``ipywidgets`` Q&A wizard in Colab/Jupyter (falls back to CLI Q&A)."""
    cfg = config or CheckConfig()
    br = bridge or MovingLinesBridge(movinglines_dir=cfg.movinglines_dir)
    out_path = Path(out_dir)
    file_stem = stem or Path(plan.source_path).stem

    try:
        import ipywidgets as widgets
        from IPython.display import HTML, display
    except ImportError:
        opts = run_cli_qa(plan, report, config=cfg)
        _, new_report, changes, paths = _apply_and_export(
            plan, report, opts, cfg, br, out_path, file_stem, generated_outputs=generated_outputs
        )
        print(
            f"Proposed plan saved: {paths['xlsx']} "
            f"(Errors: {report.error_count} -> {new_report.error_count}, "
            f"Warnings: {report.warning_count} -> {new_report.warning_count}, "
            f"{len(changes)} changes)"
        )
        return paths

    questions = build_diagnostic_questions(plan, report, config=cfg)
    if not questions:
        display(HTML(f"<p><b>{html.escape(plan.name)}:</b> No fixable issues detected!</p>"))
        return None

    header = widgets.HTML(
        f"<h3 style='margin:6px 0 2px;'>Guided Fix Wizard — {html.escape(plan.name)}</h3>"
        f"<p style='margin:0 0 8px;color:#475569;'>Current report: "
        f"<b>{report.error_count}</b> error(s), <b>{report.warning_count}</b> warning(s). "
        f"Select which fixes to apply and click <b>Generate Proposed Flight Plan</b>.</p>"
    )

    widget_map: Dict[str, Any] = {}
    rows: List[Any] = [header]
    last_cat = ""

    for q in questions:
        cat = q.get("category", "")
        if cat and cat != last_cat:
            rows.append(widgets.HTML(f"<div style='margin-top:8px;font-weight:700;color:#1e293b;border-bottom:1px solid #e2e8f0;'>{html.escape(cat)}</div>"))
            last_cat = cat

        qtype = q["type"]
        default = q["default"]
        if qtype == "bool":
            w = widgets.Checkbox(
                value=bool(default),
                description=q["prompt"],
                indent=False,
                layout=widgets.Layout(width="98%"),
            )
        elif qtype == "choice":
            # ipywidgets Dropdown takes (label, value)
            dd_opts = [(lbl, val) for val, lbl in q["options"]]
            w = widgets.Dropdown(
                options=dd_opts,
                value=default,
                description=q["title"] + ":",
                style={"description_width": "220px"},
                layout=widgets.Layout(width="95%"),
            )
        elif qtype == "float":
            w = widgets.FloatText(
                value=float(default),
                description=q["title"] + ":",
                style={"description_width": "220px"},
                layout=widgets.Layout(width="420px"),
            )
        else:
            w = widgets.Text(
                value=str(default),
                description=q["title"] + ":",
                placeholder=q["prompt"],
                style={"description_width": "220px"},
                layout=widgets.Layout(width="95%"),
            )
        widget_map[q["id"]] = w
        rows.append(w)

    btn = widgets.Button(
        description="Generate Proposed Flight Plan",
        button_style="success",
        icon="wrench",
        layout=widgets.Layout(width="280px", margin="12px 0 6px 0"),
    )
    out_area = widgets.Output()

    def _on_click(_b):
        btn.disabled = True
        btn.description = "Generating..."
        try:
            with out_area:
                out_area.clear_output(wait=True)
                answers = {qid: w.value for qid, w in widget_map.items()}
                opts = answers_to_proposal_options(answers)
                _, new_report, changes, paths = _apply_and_export(
                    plan, report, opts, cfg, br, out_path, file_stem, generated_outputs=generated_outputs
                )
                display(HTML(_render_comparison_html(report, new_report, changes, paths)))
                display(HTML(paths["html"].read_text(encoding="utf-8")))
        finally:
            btn.disabled = False
            btn.description = "Generate Proposed Flight Plan"

    btn.on_click(_on_click)
    rows.extend([btn, out_area])
    panel = widgets.VBox(rows, layout=widgets.Layout(padding="10px", border="1px solid #cbd5e1"))
    display(panel)
    return panel
