"""Live FAA Special Use Airspace (SUA) WFS fetcher mirroring moving_lines gui.py."""

from __future__ import annotations

import datetime as dt
import json
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
from pyproj import Transformer
from shapely.geometry import shape
from shapely.ops import transform as shapely_transform

from ..models import AirspaceZone
from .geometry_utils import parse_altitude_limit


WFS_BASE = (
    "https://sua.faa.gov/geoserver/wfs?SERVICE=WFS&version=1.1.0"
    "&request=GetFeature&typename=SUA%3Aschedule"
    "&outputformat=application%2Fjson&CQL_FILTER="
)


def _close_rings(gdict: Dict[str, Any]) -> Dict[str, Any]:
    t = gdict.get("type", "")
    c = gdict.get("coordinates")
    if not c:
        return gdict
    if t == "Polygon":
        return dict(gdict, coordinates=[[r + [r[0]] if r[0] != r[-1] else r for r in c]])
    if t == "MultiPolygon":
        return dict(
            gdict,
            coordinates=[[[r + [r[0]] if r[0] != r[-1] else r for r in poly] for poly in mp] for mp in c],
        )
    return gdict


def _fetch_wfs_geojson(cql: str, timeout: int = 30) -> Dict[str, Any]:
    url = WFS_BASE + urllib.parse.quote(cql)
    headers = {"User-Agent": "Mozilla/5.0 (compatible; FlightPlanChecker/0.1)"}
    resp = requests.get(url, headers=headers, timeout=timeout)
    resp.raise_for_status()
    return resp.json()


def _parse_features(
    fc: Dict[str, Any],
    status: str,
    to_4326: Transformer,
    include_training_routes: bool = False,
) -> List[AirspaceZone]:
    zones: List[AirspaceZone] = []
    for f in fc.get("features", []):
        geom_raw = f.get("geometry")
        if not geom_raw:
            continue
        props = f.get("properties") or {}
        airtype = str(props.get("airspace_type") or props.get("type") or "").strip().upper()
        # Match moving_lines gui.py: skip IFR/VFR/slow-speed training routes (I, V, S)
        if not include_training_routes and airtype and airtype[0] in {"I", "V", "S"}:
            continue

        try:
            g_3857 = shape(_close_rings(geom_raw))
            if not g_3857.is_valid:
                g_3857 = g_3857.buffer(0)
            # FAA SUA WFS returns Web Mercator (EPSG:3857); reproject to WGS84 (EPSG:4326).
            g_4326 = shapely_transform(to_4326.transform, g_3857)
            if not g_4326.is_valid:
                g_4326 = g_4326.buffer(0)
        except Exception:
            continue
        if g_4326.is_empty:
            continue

        name = str(props.get("name") or props.get("designator") or f.get("id") or "SUA")
        lo_raw = str(props.get("lower_val") or props.get("lower_limit") or props.get("min_alt") or "")
        hi_raw = str(props.get("upper_val") or props.get("upper_limit") or props.get("max_alt") or "")
        lo_ft, lo_ref = parse_altitude_limit(lo_raw)
        hi_ft, hi_ref = parse_altitude_limit(hi_raw)

        zones.append(
            AirspaceZone(
                name=name,
                airspace_type=airtype[:1] if airtype else "SUA",
                geometry=g_4326,
                lower_ft=lo_ft,
                upper_ft=hi_ft,
                lower_raw=lo_raw,
                upper_raw=hi_raw,
                lower_ref=lo_ref,
                upper_ref=hi_ref,
                status=status,
                controlling_agency=str(props.get("cont_agent") or props.get("artcc") or ""),
                source="sua.faa.gov WFS",
                metadata=props,
            )
        )
    return zones


def fetch_faa_sua_wfs(
    bbox_lonlat: Optional[Tuple[float, float, float, float]] = None,
    reference_time_utc: Optional[dt.datetime] = None,
    lookahead_hours: float = 120.0,
    cache_path: Optional[str | Path] = None,
    timeout: int = 30,
) -> Tuple[List[AirspaceZone], Optional[str]]:
    """Fetch active, scheduled, and undefined FAA SUA polygons from sua.faa.gov.

    Returns ``(zones, error_message)``. If the network fetch fails, returns ``([], err)``
    so callers can degrade gracefully to offline FAACIFP18/local airspace data.
    """
    now_utc = reference_time_utc or dt.datetime.now(dt.timezone.utc)
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=dt.timezone.utc)
    now_str = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    fut_str = (now_utc + dt.timedelta(hours=lookahead_hours)).strftime("%Y-%m-%dT%H:%M:%SZ")

    queries = [
        ("ACTIVE", f"start_time <= '{now_str}' AND end_time >= '{now_str}'"),
        ("SCHEDULED", f"(start_time >= '{now_str}' AND end_time < '{fut_str}')"),
        ("UNDEFINED", "start_time IS NULL"),
    ]

    # Try cache first if specified and recent (<6h)
    cp = Path(cache_path) if cache_path else None
    raw_by_status: Dict[str, Dict[str, Any]] = {}
    if cp and cp.is_file():
        age_sec = dt.datetime.now().timestamp() - cp.stat().st_mtime
        if age_sec < 6 * 3600:
            try:
                raw_by_status = json.loads(cp.read_text(encoding="utf-8"))
            except Exception:
                raw_by_status = {}

    if not raw_by_status:
        try:
            for status, cql in queries:
                raw_by_status[status] = _fetch_wfs_geojson(cql, timeout=timeout)
        except Exception as exc:
            return [], f"FAA SUA WFS fetch failed: {exc}"

        if cp:
            try:
                cp.parent.mkdir(parents=True, exist_ok=True)
                cp.write_text(json.dumps(raw_by_status), encoding="utf-8")
            except Exception:
                pass

    to_4326 = Transformer.from_crs(3857, 4326, always_xy=True)
    zones: List[AirspaceZone] = []
    for status, fc in raw_by_status.items():
        if isinstance(fc, dict):
            zones.extend(_parse_features(fc, status, to_4326))

    if bbox_lonlat is not None:
        from shapely.geometry import box

        clip_box = box(*bbox_lonlat)
        zones = [z for z in zones if z.geometry.intersects(clip_box)]

    return zones, None
