"""Check registry and orchestration runner."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from ..airspace import (
    FAACIFPDatabase,
    fetch_faa_sua_wfs,
    load_canadian_airspaces,
    load_firs,
    load_local_airspaces,
)
from ..models import AirspaceZone, CheckConfig, CheckReport, FIRZone, FlightPlan, Severity
from ..movinglines_bridge import MovingLinesBridge
from .airspace_check import run_airspace_check
from .airport_check import run_airport_check
from .altitude_check import run_altitude_check
from .dropsonde_check import run_dropsonde_check
from .fir_check import run_fir_check
from .physics_check import run_physics_check
from .waypoint_check import run_waypoint_check


CHECK_DESCRIPTIONS: Dict[str, str] = {
    "waypoints": "Coordinate bounds, DDD MM.M rounding/leading-zero, N/S/E/W/H numbered waypoint naming, published fix aliases, duplicates.",
    "fir": "FIR boundary entry/exit crossings, named waypoint enforcement, and FAACIFP18 fix lookup.",
    "airspace": "Altitude-aware intersection checks against Restricted, Warning, Prohibited, SUA, and local airspaces.",
    "altitude": "ATC hemispheric odd/even rule, Canadian FL290 ADS-B minimum, and NAT FL430 check.",
    "physics": "UTC monotonicity, climb/descent rate limits, speed envelope, turn radius, and ~450 NM/1 hr leg spacing.",
    "airport": "Departure/arrival airport elevation check and 20–30 min climb/descent waypoint buffer.",
    "dropsonde": "Dropsonde release checks against Canada no-drop KMZ line/villages and Greenland 15 NM coast buffer.",
}


def _should_run(check_id: str, config: CheckConfig) -> bool:
    if check_id in config.disabled_checks:
        return False
    if config.enabled_checks is not None:
        return check_id in config.enabled_checks
    return True


def load_airspace_context(
    plan: FlightPlan,
    config: CheckConfig,
    bridge: MovingLinesBridge,
) -> Tuple[List[FIRZone], List[AirspaceZone], Optional[FAACIFPDatabase], Dict[str, str], List[str]]:
    """Load FIRs, FAACIFP18, Canadian Class F, live FAA SUA WFS, and local airspace files."""
    sources: Dict[str, str] = {}
    notes: List[str] = []

    # 1. FIR boundaries (moving_lines firs.kmz)
    firs: List[FIRZone] = []
    if _should_run("fir", config) or _should_run("altitude", config):
        firs = load_firs(bridge=bridge)
        if firs:
            sources["firs"] = f"{bridge.firs_kmz.name} ({len(firs)} FIRs)" if bridge.firs_kmz else f"{len(firs)} FIRs"
        else:
            notes.append("firs.kmz not found; FIR crossing check skipped.")

    # 2. FAACIFP18 database (fixes, airports, and offline US Restricted/Warning airspace)
    faacifp: Optional[FAACIFPDatabase] = None
    cifp_path = Path(config.faacifp_path) if config.faacifp_path else bridge.faacifp_path
    if config.use_faacifp and cifp_path and cifp_path.is_file():
        faacifp = FAACIFPDatabase(cifp_path)
        faacifp.load_fixes()
        sources["faacifp18"] = f"{cifp_path.name} ({len(faacifp.fixes)} fix keys, {len(faacifp.airports)} airports)"

    # 3. Airspace polygons
    airspaces: List[AirspaceZone] = []
    if _should_run("airspace", config):
        if faacifp is not None:
            wanted = {"R", "W", "P"}
            if config.include_moa_alert:
                wanted.update({"A", "M", "U"})
            cifp_zones = faacifp.load_airspaces(include_types=wanted)
            airspaces.extend(cifp_zones)
            sources["faacifp18_sua"] = f"{len(cifp_zones)} UR zones (R/W/P" + ("/A/M/U)" if config.include_moa_alert else ")")

        if config.include_canadian:
            can_zones = load_canadian_airspaces(include_advisory=config.include_moa_alert, bridge=bridge)
            if can_zones:
                airspaces.extend(can_zones)
                sources["canadian_class_f"] = f"{len(can_zones)} zones"

        if config.use_live_sua:
            lons = [w.lon for w in plan.waypoints]
            lats = [w.lat for w in plan.waypoints]
            bbox = (min(lons) - 1.0, min(lats) - 1.0, max(lons) + 1.0, max(lats) + 1.0)
            live_zones, err = fetch_faa_sua_wfs(
                bbox_lonlat=bbox,
                lookahead_hours=config.sua_lookahead_hours,
                cache_path=config.sua_cache_path,
            )
            if err:
                notes.append(f"Live FAA SUA WFS unavailable (falling back to offline data): {err}")
                sources["faa_sua_wfs"] = f"UNAVAILABLE ({err})"
            else:
                airspaces.extend(live_zones)
                sources["faa_sua_wfs"] = f"{len(live_zones)} live/scheduled zones"

        for lp in config.local_airspace_paths:
            local_zones = load_local_airspaces(lp)
            airspaces.extend(local_zones)
            sources[f"local:{Path(lp).name}"] = f"{len(local_zones)} zones"

    return firs, airspaces, faacifp, sources, notes


def run_checks(
    plan: FlightPlan,
    config: Optional[CheckConfig] = None,
    bridge: Optional[MovingLinesBridge] = None,
    firs: Optional[List[FIRZone]] = None,
    airspaces: Optional[List[AirspaceZone]] = None,
    faacifp: Optional[FAACIFPDatabase] = None,
    data_sources: Optional[Dict[str, str]] = None,
) -> CheckReport:
    """Run all enabled flight plan validation checks and return a CheckReport."""
    cfg = config or CheckConfig()
    br = bridge or MovingLinesBridge(movinglines_dir=cfg.movinglines_dir)

    platform_name = cfg.platform_override or plan.platform_name or plan.name
    platform = br.match_platform(platform_name)

    sources: Dict[str, str] = dict(data_sources or {})
    if br.available:
        sources.setdefault("moving_lines", str(br.ml_dir))
    load_notes: List[str] = []

    if firs is None or airspaces is None or (cfg.use_faacifp and faacifp is None):
        ld_firs, ld_air, ld_cifp, ld_src, ld_notes = load_airspace_context(plan, cfg, br)
        if firs is None:
            firs = ld_firs
        if airspaces is None:
            airspaces = ld_air
        if faacifp is None:
            faacifp = ld_cifp
        for k, v in ld_src.items():
            sources.setdefault(k, v)
        load_notes.extend(ld_notes)

    report = CheckReport(
        flight_plan=plan,
        platform=platform,
        data_sources=sources,
        timestamp_utc=dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )

    from ..models import Finding

    for note in load_notes:
        report.findings.append(
            Finding(
                check_id="system",
                severity=Severity.INFO,
                code="DATA_SOURCE_NOTE",
                message=note,
            )
        )

    if _should_run("waypoints", cfg):
        report.checks_run.append("waypoints")
        report.findings.extend(run_waypoint_check(plan, cfg, br, faacifp=faacifp))

    if _should_run("fir", cfg):
        report.checks_run.append("fir")
        f_find, crossings, checked_firs = run_fir_check(plan, cfg, firs or [], br, faacifp=faacifp)
        report.findings.extend(f_find)
        report.fir_crossings = crossings
        report.checked_firs = checked_firs

    if _should_run("airspace", cfg):
        report.checks_run.append("airspace")
        a_find, intersected, nearby = run_airspace_check(plan, cfg, airspaces or [])
        report.findings.extend(a_find)
        report.intersected_airspaces = intersected
        report.nearby_airspaces = nearby

    if _should_run("altitude", cfg):
        report.checks_run.append("altitude")
        report.findings.extend(run_altitude_check(plan, cfg, platform, br, firs=firs or []))

    if _should_run("physics", cfg):
        report.checks_run.append("physics")
        report.findings.extend(run_physics_check(plan, cfg, platform, br))

    if _should_run("airport", cfg):
        report.checks_run.append("airport")
        report.findings.extend(run_airport_check(plan, cfg, platform, br, faacifp=faacifp))

    if _should_run("dropsonde", cfg):
        report.checks_run.append("dropsonde")
        report.findings.extend(run_dropsonde_check(plan, cfg, br))

    return report


__all__ = ["CHECK_DESCRIPTIONS", "load_airspace_context", "run_checks"]
