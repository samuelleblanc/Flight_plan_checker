"""Self-contained interactive HTML map report using Leaflet + inline SVG altitude profile."""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any, Dict, List

from shapely.geometry import mapping

from ..models import AirspaceZone, CheckReport, Severity


def _simplify_geojson(geom, tolerance: float = 0.005) -> Dict[str, Any]:
    try:
        sg = geom.simplify(tolerance, preserve_topology=True)
        if sg.is_empty:
            sg = geom
        return mapping(sg)
    except Exception:
        return mapping(geom)


def _zone_color(z: AirspaceZone) -> str:
    t = z.airspace_type.upper()
    if t in {"R", "P", "CYR"}:
        return "#ef4444"
    if t in {"W", "CYD", "D"}:
        return "#f97316"
    if t in {"M", "A", "U"}:
        return "#eab308"
    return "#38bdf8"


def _build_alt_profile_svg(report: CheckReport) -> str:
    wps = report.flight_plan.waypoints
    pts = []
    cum_nm = 0.0
    for i, w in enumerate(wps):
        if i > 0 and i - 1 < len(report.flight_plan.legs):
            cum_nm += report.flight_plan.legs[i - 1].dist_nm
        alt = w.effective_alt_ft
        if alt is not None:
            pts.append((cum_nm, alt, w.display_name))
    if len(pts) < 2:
        return '<div class="empty-chart">Insufficient altitude data for vertical profile.</div>'

    W, H = 680, 145
    pad_l, pad_r, pad_t, pad_b = 48, 18, 14, 24
    max_x = max(p[0] for p in pts) or 1.0
    max_y = max(p[1] for p in pts) or 1000.0
    max_y = max(max_y * 1.12, 1000.0)

    def sx(x: float) -> float:
        return pad_l + (x / max_x) * (W - pad_l - pad_r)

    def sy(y: float) -> float:
        return pad_t + (1.0 - y / max_y) * (H - pad_t - pad_b)

    poly_coords = " ".join(f"{sx(x):.1f},{sy(y):.1f}" for x, y, _ in pts)
    area_coords = f"{sx(pts[0][0]):.1f},{sy(0):.1f} {poly_coords} {sx(pts[-1][0]):.1f},{sy(0):.1f}"

    circles = "\n".join(
        f'<circle cx="{sx(x):.1f}" cy="{sy(y):.1f}" r="3.2" fill="#38bdf8" stroke="#0f172a" stroke-width="1">'
        f'<title>{html.escape(name)}: {y:.0f} ft @ {x:.1f} NM</title></circle>'
        for x, y, name in pts
    )

    grid_lines = []
    for frac in (0.0, 0.5, 1.0):
        val = max_y * frac
        yy = sy(val)
        grid_lines.append(
            f'<line x1="{pad_l}" y1="{yy:.1f}" x2="{W - pad_r}" y2="{yy:.1f}" stroke="#334155" stroke-dasharray="3,3"/>'
            f'<text x="{pad_l - 6}" y="{yy + 4:.1f}" text-anchor="end" fill="#94a3b8" font-size="10">{val / 1000:.1f}k</text>'
        )

    return f"""
    <svg viewBox="0 0 {W} {H}" class="alt-svg" role="img" aria-label="Flight altitude profile">
      {''.join(grid_lines)}
      <polygon points="{area_coords}" fill="rgba(56,189,248,0.16)" />
      <polyline points="{poly_coords}" fill="none" stroke="#38bdf8" stroke-width="2.2" />
      {circles}
      <text x="{pad_l}" y="{H - 6}" fill="#94a3b8" font-size="10">0 NM</text>
      <text x="{W - pad_r}" y="{H - 6}" text-anchor="end" fill="#94a3b8" font-size="10">{max_x:.0f} NM</text>
    </svg>
    """


def write_html_map_report(report: CheckReport, output_path: str | Path) -> Path:
    """Write a self-contained interactive Leaflet HTML map + audit dashboard."""
    fp = report.flight_plan
    p = Path(output_path)
    p.parent.mkdir(parents=True, exist_ok=True)

    track_latlon = [[w.lat, w.lon] for w in fp.waypoints]
    wp_data = [
        {
            "name": w.display_name,
            "lat": w.lat,
            "lon": w.lon,
            "alt_ft": round(w.effective_alt_ft, 0) if w.effective_alt_ft is not None else None,
            "utc": round(w.utc_hours, 2) if w.utc_hours is not None else None,
            "comments": w.comments,
        }
        for w in fp.waypoints
    ]

    fir_features = [
        {
            "type": "Feature",
            "properties": {"code": f.code, "name": f.name},
            "geometry": _simplify_geojson(f.geometry, tolerance=0.015),
        }
        for f in report.checked_firs
    ]

    intersected_ids = {id(z) for z in report.intersected_airspaces}
    # Merge nearby + intersected preserving uniqueness
    air_pool: List[AirspaceZone] = []
    seen_ids = set()
    for z in list(report.intersected_airspaces) + list(report.nearby_airspaces):
        if id(z) not in seen_ids:
            seen_ids.add(id(z))
            air_pool.append(z)

    airspace_features = [
        {
            "type": "Feature",
            "properties": {
                "name": z.name,
                "type": z.airspace_type,
                "altitude": z.altitude_summary(),
                "status": z.status,
                "source": z.source,
                "color": _zone_color(z),
                "intersected": id(z) in intersected_ids,
            },
            "geometry": _simplify_geojson(z.geometry, tolerance=0.003),
        }
        for z in air_pool
    ]

    issue_pins = [
        {
            "severity": f.severity.value,
            "check_id": f.check_id,
            "code": f.code,
            "message": f.message,
            "recommendation": f.recommendation,
            "lat": f.lat,
            "lon": f.lon,
        }
        for f in report.findings
        if f.lat is not None and f.lon is not None and f.severity != Severity.INFO
    ]

    crossing_pins = [
        {
            "from_fir": c.from_fir or "OUT",
            "to_fir": c.to_fir or "OUT",
            "lat": c.lat,
            "lon": c.lon,
            "ok": c.has_named_waypoint,
            "nearest_wp": c.nearest_wp_name,
            "dist_nm": c.nearest_wp_dist_nm,
            "suggested": c.suggested_fix[0] if c.suggested_fix else None,
        }
        for c in report.fir_crossings
    ]

    payload = {
        "track": track_latlon,
        "waypoints": wp_data,
        "firs": {"type": "FeatureCollection", "features": fir_features},
        "airspaces": {"type": "FeatureCollection", "features": airspace_features},
        "issues": issue_pins,
        "crossings": crossing_pins,
    }
    payload_json = json.dumps(payload).replace("</", "<\\/")

    status_color = {"PASS": "#22c55e", "PASS_WITH_WARNINGS": "#eab308", "FAIL": "#ef4444"}.get(
        report.status, "#94a3b8"
    )
    order = {Severity.ERROR: 0, Severity.WARNING: 1, Severity.INFO: 2}
    rows_html = []
    for f in sorted(report.findings, key=lambda x: (order[x.severity], x.check_id)):
        sev_cls = f.severity.value.lower()
        coords = f"{f.lat:.4f}, {f.lon:.4f}" if f.lat is not None and f.lon is not None else "—"
        click_attr = (
            f' onclick="focusPoint({f.lat},{f.lon})" style="cursor:pointer"'
            if f.lat is not None and f.lon is not None
            else ""
        )
        rows_html.append(
            f'<tr class="row-{sev_cls}" data-sev="{f.severity.value}"{click_attr}>'
            f'<td><span class="pill pill-{sev_cls}">{f.severity.value}</span></td>'
            f'<td><code>{html.escape(f.check_id)}</code></td>'
            f'<td>{html.escape(f.message)}'
            + (f'<div class="rec">↳ {html.escape(f.recommendation)}</div>' if f.recommendation else "")
            + f'</td><td class="mono">{coords}</td></tr>'
        )

    alt_svg = _build_alt_profile_svg(report)
    plat_str = report.platform.platform if report.platform else (fp.platform_name or "unknown")
    t_str = f"{fp.total_time_min:.0f} min" if fp.total_time_min is not None else "n/a"

    doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Flight Plan Audit — {html.escape(fp.name)}</title>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css" />
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<style>
  :root {{
    --bg: #0b1120; --panel: #111827; --border: #1f2937;
    --text: #e5e7eb; --muted: #9ca3af; --accent: #38bdf8;
    --err: #ef4444; --warn: #f59e0b; --ok: #22c55e;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; background: var(--bg); color: var(--text); }}
  header {{ display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; padding: 14px 20px; background: var(--panel); border-bottom: 1px solid var(--border); }}
  header h1 {{ margin: 0; font-size: 18px; letter-spacing: 0.2px; }}
  .meta {{ color: var(--muted); font-size: 12px; margin-top: 3px; }}
  .status-badge {{ padding: 6px 12px; border-radius: 999px; font-weight: 700; font-size: 12px; background: {status_color}22; color: {status_color}; border: 1px solid {status_color}; }}
  .kpis {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(120px, 1fr)); gap: 10px; padding: 12px 20px; background: #0f172a; border-bottom: 1px solid var(--border); }}
  .kpi {{ background: var(--panel); border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px; }}
  .kpi .lbl {{ font-size: 11px; color: var(--muted); text-transform: uppercase; }}
  .kpi .val {{ font-size: 20px; font-weight: 700; margin-top: 2px; }}
  .grid {{ display: grid; grid-template-columns: 1.45fr 1fr; gap: 14px; padding: 14px 20px; }}
  @media (max-width: 980px) {{ .grid {{ grid-template-columns: 1fr; }} }}
  .card {{ background: var(--panel); border: 1px solid var(--border); border-radius: 10px; overflow: hidden; display: flex; flex-direction: column; }}
  .card-hdr {{ display: flex; align-items: center; justify-content: space-between; padding: 10px 14px; border-bottom: 1px solid var(--border); font-size: 13px; font-weight: 600; }}
  #map {{ height: 520px; width: 100%; background: #0f172a; }}
  .alt-wrap {{ padding: 10px 14px; border-top: 1px solid var(--border); }}
  .alt-svg {{ width: 100%; height: auto; display: block; }}
  .empty-chart {{ color: var(--muted); font-size: 12px; padding: 12px 0; }}
  .filters button {{ background: #1f2937; color: var(--text); border: 1px solid #374151; border-radius: 6px; padding: 3px 8px; font-size: 11px; cursor: pointer; margin-left: 4px; }}
  .filters button.active {{ background: var(--accent); color: #082f49; border-color: var(--accent); font-weight: 600; }}
  .table-wrap {{ max-height: 640px; overflow: auto; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 12px; }}
  th, td {{ text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--border); vertical-align: top; }}
  th {{ position: sticky; top: 0; background: #0f172a; color: var(--muted); font-weight: 600; }}
  tr:hover {{ background: #1e293b; }}
  .pill {{ display: inline-block; padding: 2px 6px; border-radius: 4px; font-size: 10px; font-weight: 700; }}
  .pill-error {{ background: #ef444425; color: #f87171; border: 1px solid #ef444466; }}
  .pill-warning {{ background: #f59e0b25; color: #fbbf24; border: 1px solid #f59e0b66; }}
  .pill-info {{ background: #38bdf822; color: #7dd3fc; border: 1px solid #38bdf855; }}
  .rec {{ color: var(--muted); font-size: 11px; margin-top: 3px; }}
  .mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11px; white-space: nowrap; }}
  .legend {{ display: flex; flex-wrap: wrap; gap: 12px; padding: 8px 14px; font-size: 11px; color: var(--muted); border-top: 1px solid var(--border); }}
  .dot {{ display: inline-block; width: 9px; height: 9px; border-radius: 50%; margin-right: 5px; vertical-align: middle; }}
</style>
</head>
<body>
<header>
  <div>
    <h1>Research Flight Plan Check — {html.escape(fp.name)}</h1>
    <div class="meta">Platform: {html.escape(plat_str)} · Date: {html.escape(fp.date_str or 'n/a')} · Source: {html.escape(Path(fp.source_path).name)} · Generated {html.escape(report.timestamp_utc)}</div>
  </div>
  <div class="status-badge">{html.escape(report.status)}</div>
</header>

<div class="kpis">
  <div class="kpi"><div class="lbl">Errors</div><div class="val" style="color:var(--err)">{report.error_count}</div></div>
  <div class="kpi"><div class="lbl">Warnings</div><div class="val" style="color:var(--warn)">{report.warning_count}</div></div>
  <div class="kpi"><div class="lbl">FIR Crossings</div><div class="val" style="color:var(--accent)">{len(report.fir_crossings)}</div></div>
  <div class="kpi"><div class="lbl">Airspace Hits</div><div class="val" style="color:#fb923c">{len(report.intersected_airspaces)}</div></div>
  <div class="kpi"><div class="lbl">Distance</div><div class="val">{fp.total_dist_nm:.0f} <span style="font-size:12px;color:var(--muted)">NM</span></div></div>
  <div class="kpi"><div class="lbl">Duration</div><div class="val">{t_str}</div></div>
</div>

<div class="grid">
  <div class="card">
    <div class="card-hdr"><span>Route, FIR Boundaries &amp; Airspace Map</span><span style="color:var(--muted);font-weight:400;font-size:11px">Click any finding row to zoom</span></div>
    <div id="map"></div>
    <div class="legend">
      <span><span class="dot" style="background:#38bdf8"></span>Flight Track</span>
      <span><span class="dot" style="background:#a78bfa"></span>FIR Boundary</span>
      <span><span class="dot" style="background:#ef4444"></span>Restricted / Prohibited</span>
      <span><span class="dot" style="background:#f97316"></span>Warning / Danger</span>
      <span><span class="dot" style="background:#eab308"></span>MOA / Alert</span>
    </div>
    <div class="alt-wrap">{alt_svg}</div>
  </div>

  <div class="card">
    <div class="card-hdr">
      <span>Findings ({len(report.findings)})</span>
      <div class="filters">
        <button class="active" onclick="filterSev('ALL', this)">All</button>
        <button onclick="filterSev('ERROR', this)">Errors</button>
        <button onclick="filterSev('WARNING', this)">Warn</button>
        <button onclick="filterSev('INFO', this)">Info</button>
      </div>
    </div>
    <div class="table-wrap">
      <table>
        <thead><tr><th>Sev</th><th>Check</th><th>Details</th><th>Coords</th></tr></thead>
        <tbody id="findings-body">
          {''.join(rows_html) if rows_html else '<tr><td colspan="4" style="color:var(--muted);padding:16px">No findings — all checks passed.</td></tr>'}
        </tbody>
      </table>
    </div>
  </div>
</div>

<script>
const DATA = {payload_json};
const map = L.map('map', {{ preferCanvas: true }});
L.tileLayer('https://{{s}}.basemaps.cartocdn.com/dark_all/{{z}}/{{x}}/{{y}}{{r}}.png', {{
  attribution: '&copy; OpenStreetMap &copy; CARTO',
  maxZoom: 18
}}).addTo(map);

const firLayer = L.geoJSON(DATA.firs, {{
  style: {{ color: '#a78bfa', weight: 1.5, dashArray: '6,5', fillOpacity: 0.02 }},
  onEachFeature: (f, layer) => layer.bindTooltip(`FIR ${{f.properties.code}} — ${{f.properties.name}}`)
}}).addTo(map);

const airLayer = L.geoJSON(DATA.airspaces, {{
  style: f => ({{
    color: f.properties.color,
    weight: f.properties.intersected ? 2.5 : 1.0,
    fillColor: f.properties.color,
    fillOpacity: f.properties.intersected ? 0.32 : 0.09,
  }}),
  onEachFeature: (f, layer) => {{
    const p = f.properties;
    layer.bindPopup(`<b>${{p.name}}</b> (${{p.type}})<br>Alt: ${{p.altitude}}<br>Status: ${{p.status}}<br>Source: ${{p.source}}` + (p.intersected ? '<br><b style="color:#ef4444">INTERSECTED</b>' : ''));
  }}
}}).addTo(map);

const trackLine = L.polyline(DATA.track, {{ color: '#38bdf8', weight: 3.2, opacity: 0.95 }}).addTo(map);

DATA.waypoints.forEach((w, idx) => {{
  const isEnd = idx === 0 || idx === DATA.waypoints.length - 1;
  L.circleMarker([w.lat, w.lon], {{
    radius: isEnd ? 6 : 4,
    color: '#0b1120', weight: 1.5,
    fillColor: isEnd ? '#22c55e' : '#38bdf8', fillOpacity: 1
  }}).bindTooltip(`${{w.name}}${{w.alt_ft !== null ? ' · ' + w.alt_ft + ' ft' : ''}}`).addTo(map);
}});

DATA.crossings.forEach(c => {{
  L.circleMarker([c.lat, c.lon], {{
    radius: 7,
    color: c.ok ? '#22c55e' : '#ef4444',
    weight: 2.5,
    fillColor: c.ok ? '#22c55e' : '#ef4444',
    fillOpacity: 0.35
  }}).bindPopup(`<b>FIR ${{c.from_fir}} → ${{c.to_fir}}</b><br>Nearest WP: ${{c.nearest_wp}} (${{c.dist_nm}} NM)<br>Status: ${{c.ok ? 'OK' : 'NEEDS NAMED WP'}}` + (c.suggested ? `<br>Suggested fix: <b>${{c.suggested}}</b>` : '')).addTo(map);
}});

DATA.issues.forEach(iss => {{
  const col = iss.severity === 'ERROR' ? '#ef4444' : '#f59e0b';
  L.circleMarker([iss.lat, iss.lon], {{
    radius: 6.5, color: '#fff', weight: 1.2, fillColor: col, fillOpacity: 0.92
  }}).bindPopup(`<b>[${{iss.severity}}] ${{iss.code}}</b><br>${{iss.message}}` + (iss.recommendation ? `<br><i>${{iss.recommendation}}</i>` : '')).addTo(map);
}});

if (DATA.track.length > 0) {{
  map.fitBounds(trackLine.getBounds().pad(0.25));
}} else {{
  map.setView([36, -118], 5);
}}

L.control.layers(null, {{
  'Flight Track': trackLine,
  'FIR Boundaries': firLayer,
  'Airspaces': airLayer,
}}).addTo(map);

function focusPoint(lat, lon) {{
  map.setView([lat, lon], Math.max(map.getZoom(), 8));
}}

function filterSev(sev, btn) {{
  document.querySelectorAll('.filters button').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  document.querySelectorAll('#findings-body tr').forEach(tr => {{
    tr.style.display = (sev === 'ALL' || tr.dataset.sev === sev) ? '' : 'none';
  }});
}}
</script>
</body>
</html>
"""
    p.write_text(doc, encoding="utf-8")
    return p
