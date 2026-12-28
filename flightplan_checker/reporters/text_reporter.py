"""Terminal and Markdown reporters for flight plan CheckReports."""

from __future__ import annotations

from pathlib import Path

from ..models import CheckReport, Severity


_BADGE = {
    Severity.ERROR: "[ERROR]",
    Severity.WARNING: "[WARN ]",
    Severity.INFO: "[INFO ]",
}


def format_terminal_summary(report: CheckReport, verbose: bool = True) -> str:
    """Format a compact, readable terminal summary."""
    fp = report.flight_plan
    plat = report.platform.platform if report.platform else (fp.platform_name or "unknown")
    t_str = f"{fp.total_time_min:.0f} min" if fp.total_time_min is not None else "n/a"
    alt_str = f"{fp.max_alt_ft:.0f} ft" if fp.max_alt_ft is not None else "n/a"

    lines = [
        "=" * 74,
        f"FLIGHT PLAN CHECK: {fp.name}  [{report.status}]",
        "-" * 74,
        f"  Source   : {fp.source_path} ({fp.source_format})",
        f"  Platform : {plat} | Date: {fp.date_str or 'n/a'} | Campaign: {fp.campaign or 'n/a'}",
        f"  Track    : {len(fp.waypoints)} WPs, {len(fp.legs)} legs, {fp.total_dist_nm:.1f} NM ({fp.total_dist_km:.1f} km), {t_str}, max alt {alt_str}",
        f"  Checks   : {', '.join(report.checks_run)}",
        f"  Results  : {report.error_count} ERROR(s), {report.warning_count} WARNING(s), {report.info_count} INFO | "
        f"{len(report.fir_crossings)} FIR crossing(s) | {len(report.intersected_airspaces)} airspace hit(s)",
        "-" * 74,
    ]

    if report.fir_crossings:
        lines.append("FIR Crossings:")
        for c in report.fir_crossings:
            tag = "OK" if c.has_named_waypoint else "NEEDS NAMED WP"
            pub = ""
            if c.is_published_fix is True:
                pub = " [FAACIFP18]"
            elif c.is_published_fix is False:
                pub = " [UNPUBLISHED]"
            sug = (
                f" | Suggest: {c.suggested_fix[0]} ({c.suggested_fix[1]:.4f}, {c.suggested_fix[2]:.4f}; {c.suggested_fix[3]:.1f} NM)"
                if c.suggested_fix
                else f" | Boundary: ({c.lat:.4f}, {c.lon:.4f})"
            )
            lines.append(
                f"  - Leg {c.leg_index + 1}: {c.from_fir or 'OUT'} -> {c.to_fir or 'OUT'} @ ({c.lat:.4f}, {c.lon:.4f}) "
                f"| Nearest WP: {c.nearest_wp_name} ({c.nearest_wp_dist_nm:.1f} NM) [{tag}]{pub}{sug}"
            )
        lines.append("")

    if report.findings:
        lines.append("Findings:")
        order = {Severity.ERROR: 0, Severity.WARNING: 1, Severity.INFO: 2}
        for f in sorted(report.findings, key=lambda x: (order[x.severity], x.check_id, x.leg_index or -1)):
            if not verbose and f.severity == Severity.INFO:
                continue
            lines.append(f"  {_BADGE[f.severity]} ({f.check_id}/{f.code}) {f.message}")
            if verbose and f.recommendation:
                lines.append(f"            -> {f.recommendation}")
    else:
        lines.append("No issues found.")

    lines.append("=" * 74)
    return "\n".join(lines)


def format_markdown(report: CheckReport) -> str:
    """Format a structured Markdown audit report."""
    fp = report.flight_plan
    plat = report.platform.platform if report.platform else (fp.platform_name or "unknown")
    t_str = f"{fp.total_time_min:.0f} min" if fp.total_time_min is not None else "n/a"
    alt_str = f"{fp.max_alt_ft:.0f} ft MSL" if fp.max_alt_ft is not None else "n/a"

    md = [
        f"# Flight Plan Check Report — {fp.name}",
        "",
        f"**Overall Status:** `{report.status}`  ",
        f"**Generated (UTC):** `{report.timestamp_utc}`  ",
        f"**Source File:** `{fp.source_path}` (`{fp.source_format}`)  ",
        f"**Platform:** `{plat}` | **Date:** `{fp.date_str or 'n/a'}` | **Campaign:** `{fp.campaign or 'n/a'}`",
        "",
        "## Summary",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Waypoints / Legs | {len(fp.waypoints)} / {len(fp.legs)} |",
        f"| Distance | {fp.total_dist_nm:.1f} NM ({fp.total_dist_km:.1f} km) |",
        f"| Total Time | {t_str} |",
        f"| Max Altitude | {alt_str} |",
        f"| Errors | {report.error_count} |",
        f"| Warnings | {report.warning_count} |",
        f"| Info | {report.info_count} |",
        f"| FIR Crossings | {len(report.fir_crossings)} |",
        f"| Intersected Airspaces | {len(report.intersected_airspaces)} |",
        "",
        "## Data Sources",
        "",
    ]
    for k, v in report.data_sources.items():
        md.append(f"- **{k}:** `{v}`")
    md.append("")

    if report.fir_crossings:
        md.extend([
            "## FIR Crossings",
            "",
            "| Leg | Transition | Coordinates | Nearest WP | Dist (NM) | Named? | FAACIFP18? | Suggested Fix |",
            "|---|---|---|---|---|---|---|---|",
        ])
        for c in report.fir_crossings:
            pub = "Yes" if c.is_published_fix is True else ("No" if c.is_published_fix is False else "N/A")
            sug = (
                f"`{c.suggested_fix[0]}` (`{c.suggested_fix[1]:.4f}, {c.suggested_fix[2]:.4f}`; {c.suggested_fix[3]:.1f} NM)"
                if c.suggested_fix
                else f"`{c.lat:.4f}, {c.lon:.4f}`"
            )
            md.append(
                f"| {c.leg_index + 1} | `{c.from_fir or 'OUT'} → {c.to_fir or 'OUT'}` | "
                f"`{c.lat:.4f}, {c.lon:.4f}` | `{c.nearest_wp_name}` | "
                f"{c.nearest_wp_dist_nm:.1f} | {'Yes' if c.has_named_waypoint else '**No**'} | {pub} | {sug} |"
            )
        md.append("")

    if report.intersected_airspaces:
        md.extend([
            "## Intersected Airspaces",
            "",
            "| Name | Type | Altitude Band | Status | Source |",
            "|---|---|---|---|---|",
        ])
        for z in report.intersected_airspaces:
            md.append(
                f"| **{z.name}** | `{z.airspace_type}` | `{z.altitude_summary()}` | `{z.status}` | `{z.source}` |"
            )
        md.append("")

    md.extend(["## Findings", ""])
    if not report.findings:
        md.append("No findings — all checks passed.")
    else:
        order = {Severity.ERROR: 0, Severity.WARNING: 1, Severity.INFO: 2}
        md.extend([
            "| Severity | Check | Code | Message | Recommendation |",
            "|---|---|---|---|---|",
        ])
        for f in sorted(report.findings, key=lambda x: (order[x.severity], x.check_id, x.leg_index or -1)):
            msg = f.message.replace("|", "\\|")
            rec = (f.recommendation or "—").replace("|", "\\|")
            md.append(f"| **{f.severity.value}** | `{f.check_id}` | `{f.code}` | {msg} | {rec} |")
    md.append("")
    return "\n".join(md)


def write_markdown_report(report: CheckReport, output_path: str | Path) -> Path:
    p = Path(output_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(format_markdown(report), encoding="utf-8")
    return p
