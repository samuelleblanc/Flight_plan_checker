"""Departure/arrival airport altitude and 20–30 min climb/descent buffer checker."""

from __future__ import annotations

from typing import List, Optional, Tuple

from ..airspace.faacifp import FAACIFPDatabase
from ..models import CheckConfig, Finding, FlightPlan, PlatformProfile, Severity, Waypoint
from ..movinglines_bridge import MovingLinesBridge


def _resolve_airport_elevation(
    wp: Waypoint,
    override_alt_ft: Optional[float],
    faacifp: Optional[FAACIFPDatabase],
) -> Tuple[Optional[float], str]:
    """Return (elevation_ft_or_None, source_label)."""
    if override_alt_ft is not None:
        return override_alt_ft, "user override"
    if faacifp is not None:
        ident = (wp.name or "").strip().upper()
        if ident and ident in faacifp.airports and faacifp.airports[ident].elevation_ft is not None:
            ap = faacifp.airports[ident]
            return ap.elevation_ft, f"FAACIFP18 ({ap.ident})"
        near = faacifp.nearest_airport(wp.lat, wp.lon, max_dist_nm=10.0)
        if near is not None and near[0].elevation_ft is not None:
            ap, dist = near
            return ap.elevation_ft, f"FAACIFP18 ({ap.ident}, {dist:.1f} NM away)"
    return None, "unknown"


def _estimate_elapsed_min(
    plan: FlightPlan,
    start_idx: int,
    end_idx: int,
    platform: Optional[PlatformProfile],
    bridge: MovingLinesBridge,
) -> Tuple[Optional[float], str]:
    """Return elapsed flight time [min] between waypoint indices (inclusive range)."""
    if start_idx == end_idx:
        return 0.0, "exact"
    lo, hi = (start_idx, end_idx) if start_idx < end_idx else (end_idx, start_idx)
    w_lo, w_hi = plan.waypoints[lo], plan.waypoints[hi]
    if w_lo.utc_hours is not None and w_hi.utc_hours is not None and (w_hi.utc_hours - w_lo.utc_hours) >= 0:
        return (w_hi.utc_hours - w_lo.utc_hours) * 60.0, "UTC"

    # Fall back to summing leg dt_min or estimating from platform speed
    total_min = 0.0
    all_have_dt = True
    for leg in plan.legs[lo:hi]:
        if leg.dt_min is not None and leg.dt_min > 0:
            total_min += leg.dt_min
        else:
            all_have_dt = False
            break
    if all_have_dt and total_min > 0:
        return total_min, "leg_time"

    total_km = sum(leg.dist_km for leg in plan.legs[lo:hi])
    spd_ms = bridge.expected_speed_ms(3000.0, profile=platform) or 130.0
    return (total_km / max(spd_ms / 1000.0, 0.02)) / 60.0, "estimated from distance"


def run_airport_check(
    plan: FlightPlan,
    config: CheckConfig,
    platform: Optional[PlatformProfile],
    bridge: MovingLinesBridge,
    faacifp: Optional[FAACIFPDatabase] = None,
) -> List[Finding]:
    """Check start/stop airport elevation and 20–30 min climb/descent waypoint buffer."""
    findings: List[Finding] = []
    if len(plan.waypoints) < 2:
        return findings

    dep = plan.waypoints[0]
    arr = plan.waypoints[-1]

    dep_elev, dep_src = _resolve_airport_elevation(dep, config.departure_alt_ft, faacifp)
    arr_elev, arr_src = _resolve_airport_elevation(arr, config.arrival_alt_ft, faacifp)

    # 1. Start and stop at airport altitude
    for role, wp, elev, src in [
        ("Departure", dep, dep_elev, dep_src),
        ("Arrival", arr, arr_elev, arr_src),
    ]:
        wp_alt = wp.effective_alt_ft
        if wp_alt is None:
            findings.append(
                Finding(
                    check_id="airport",
                    severity=Severity.WARNING,
                    code=f"{role.upper()}_ALT_MISSING",
                    message=f"{role} waypoint {wp.display_name} has no altitude specified.",
                    wp_index=wp.index,
                    lat=wp.lat,
                    lon=wp.lon,
                    recommendation=f"Set {role.lower()} waypoint altitude to airport field elevation"
                    + (f" (~{elev:.0f} ft MSL per {src})." if elev is not None else "."),
                )
            )
            continue

        if elev is not None:
            diff = abs(wp_alt - elev)
            if diff > config.airport_alt_tolerance_ft:
                sev = Severity.ERROR if diff > max(config.airport_alt_tolerance_ft * 2.5, 1500.0) else Severity.WARNING
                findings.append(
                    Finding(
                        check_id="airport",
                        severity=sev,
                        code=f"{role.upper()}_ALT_MISMATCH",
                        message=(
                            f"{role} waypoint {wp.display_name} altitude ({wp_alt:.0f} ft) differs from "
                            f"airport elevation ({elev:.0f} ft per {src}) by {diff:.0f} ft."
                        ),
                        wp_index=wp.index,
                        lat=wp.lat,
                        lon=wp.lon,
                        alt_ft=wp_alt,
                        recommendation=f"Set {role.lower()} waypoint altitude to {elev:.0f} ft MSL.",
                        details={"wp_alt_ft": round(wp_alt, 1), "airport_elev_ft": round(elev, 1), "source": src},
                    )
                )
        else:
            # No known airport elevation — flag obviously airborne start/end (> 6,000 ft MSL or near cruise)
            max_alt = plan.max_alt_ft or wp_alt
            if max_alt >= 5000.0 and wp_alt >= 0.5 * max_alt:
                findings.append(
                    Finding(
                        check_id="airport",
                        severity=Severity.WARNING,
                        code=f"{role.upper()}_ALT_AIRBORNE",
                        message=(
                            f"{role} waypoint {wp.display_name} starts/ends at {wp_alt:.0f} ft MSL "
                            f"(airport elevation unknown; appears to be near cruise altitude)."
                        ),
                        wp_index=wp.index,
                        lat=wp.lat,
                        lon=wp.lon,
                        alt_ft=wp_alt,
                        recommendation="Start and stop the flight plan at airport field elevation, or pass --dep-alt / --arr-alt.",
                    )
                )

    # 2. Climb / Descent buffer check (~20–30 minutes from airport)
    alts = [w.effective_alt_ft for w in plan.waypoints]
    finite_alts = [a for a in alts if a is not None]
    if not finite_alts or len(plan.waypoints) < 3:
        if finite_alts and (max(finite_alts) - min(finite_alts)) >= config.climb_cruise_alt_threshold_ft:
            findings.append(
                Finding(
                    check_id="airport",
                    severity=Severity.WARNING,
                    code="CLIMB_BUFFER_NO_WAYPOINTS",
                    message=(
                        "Flight plan has fewer than 3 waypoints despite a significant altitude change; "
                        f"no {config.climb_buffer_min_target:.0f}–{config.climb_buffer_max_target:.0f} min climb/descent waypoint is present."
                    ),
                    recommendation=(
                        f"Add climb (TOC) and descent (TOD) waypoints approximately "
                        f"{config.climb_buffer_min_target:.0f}–{config.climb_buffer_max_target:.0f} min from departure/arrival airports."
                    ),
                )
            )
        return findings

    base_dep = dep_elev if dep_elev is not None else (dep.effective_alt_ft or 0.0)
    base_arr = arr_elev if arr_elev is not None else (arr.effective_alt_ft or 0.0)
    cruise_ft = max(finite_alts)

    # Departure climb buffer: find first waypoint reaching within 1,000 ft of cruise (or >= 85% of delta)
    dep_delta = cruise_ft - base_dep
    if dep_delta >= config.climb_cruise_alt_threshold_ft:
        toc_thresh = base_dep + min(dep_delta - 1000.0, dep_delta * 0.85)
        toc_idx = next(
            (i for i, a in enumerate(alts) if i > 0 and a is not None and a >= toc_thresh),
            None,
        )
        if toc_idx is not None:
            t_min, t_src = _estimate_elapsed_min(plan, 0, toc_idx, platform, bridge)
            toc_wp = plan.waypoints[toc_idx]
            if t_min is not None:
                if t_min < config.climb_buffer_min_low:
                    findings.append(
                        Finding(
                            check_id="airport",
                            severity=Severity.ERROR,
                            code="CLIMB_BUFFER_TOO_SHORT",
                            message=(
                                f"Departure climb reaches {toc_wp.effective_alt_ft:.0f} ft at {toc_wp.display_name} "
                                f"only {t_min:.1f} min ({t_src}) after departure (recommended: "
                                f"{config.climb_buffer_min_target:.0f}–{config.climb_buffer_max_target:.0f} min)."
                            ),
                            wp_index=toc_idx,
                            leg_index=0,
                            lat=toc_wp.lat,
                            lon=toc_wp.lon,
                            alt_ft=toc_wp.effective_alt_ft,
                            recommendation=(
                                f"Add or move a climb waypoint roughly {config.climb_buffer_min_target:.0f}–"
                                f"{config.climb_buffer_max_target:.0f} min after {dep.display_name} to allow climb to cruise altitude."
                            ),
                            details={"elapsed_min": round(t_min, 1), "time_source": t_src},
                        )
                    )
                elif t_min < config.climb_buffer_min_target:
                    findings.append(
                        Finding(
                            check_id="airport",
                            severity=Severity.WARNING,
                            code="CLIMB_BUFFER_MARGINAL",
                            message=(
                                f"Departure climb reaches {toc_wp.effective_alt_ft:.0f} ft at {toc_wp.display_name} "
                                f"{t_min:.1f} min ({t_src}) after departure — slightly below the recommended "
                                f"{config.climb_buffer_min_target:.0f}–{config.climb_buffer_max_target:.0f} min buffer."
                            ),
                            wp_index=toc_idx,
                            lat=toc_wp.lat,
                            lon=toc_wp.lon,
                            alt_ft=toc_wp.effective_alt_ft,
                            recommendation=(
                                f"Confirm aircraft climb performance or allow {config.climb_buffer_min_target:.0f}–"
                                f"{config.climb_buffer_max_target:.0f} min to reach cruise."
                            ),
                            details={"elapsed_min": round(t_min, 1), "time_source": t_src},
                        )
                    )
                elif t_min > config.climb_buffer_max_target * 1.5 and toc_idx == 1:
                    findings.append(
                        Finding(
                            check_id="airport",
                            severity=Severity.INFO,
                            code="CLIMB_BUFFER_NO_INTERMEDIATE_TOC",
                            message=(
                                f"First waypoint after departure ({toc_wp.display_name}) is {t_min:.1f} min ({t_src}) away; "
                                f"consider adding a dedicated climb/TOC waypoint around "
                                f"{config.climb_buffer_min_target:.0f}–{config.climb_buffer_max_target:.0f} min out."
                            ),
                            wp_index=toc_idx,
                            lat=toc_wp.lat,
                            lon=toc_wp.lon,
                            alt_ft=toc_wp.effective_alt_ft,
                        )
                    )

    # Arrival descent buffer: find last waypoint at/near cruise before final descent
    arr_delta = cruise_ft - base_arr
    if arr_delta >= config.climb_cruise_alt_threshold_ft:
        tod_thresh = base_arr + min(arr_delta - 1000.0, arr_delta * 0.85)
        tod_idx = next(
            (i for i in range(len(alts) - 2, -1, -1) if alts[i] is not None and alts[i] >= tod_thresh),
            None,
        )
        if tod_idx is not None:
            t_min, t_src = _estimate_elapsed_min(plan, tod_idx, len(plan.waypoints) - 1, platform, bridge)
            tod_wp = plan.waypoints[tod_idx]
            if t_min is not None:
                if t_min < config.climb_buffer_min_low:
                    findings.append(
                        Finding(
                            check_id="airport",
                            severity=Severity.ERROR,
                            code="DESCENT_BUFFER_TOO_SHORT",
                            message=(
                                f"Arrival descent from {tod_wp.effective_alt_ft:.0f} ft at {tod_wp.display_name} "
                                f"allows only {t_min:.1f} min ({t_src}) before landing (recommended: "
                                f"{config.climb_buffer_min_target:.0f}–{config.climb_buffer_max_target:.0f} min)."
                            ),
                            wp_index=tod_idx,
                            leg_index=len(plan.legs) - 1,
                            lat=tod_wp.lat,
                            lon=tod_wp.lon,
                            alt_ft=tod_wp.effective_alt_ft,
                            recommendation=(
                                f"Place a Top-of-Descent (TOD) waypoint roughly {config.climb_buffer_min_target:.0f}–"
                                f"{config.climb_buffer_max_target:.0f} min before {arr.display_name}."
                            ),
                            details={"elapsed_min": round(t_min, 1), "time_source": t_src},
                        )
                    )
                elif t_min < config.climb_buffer_min_target:
                    findings.append(
                        Finding(
                            check_id="airport",
                            severity=Severity.WARNING,
                            code="DESCENT_BUFFER_MARGINAL",
                            message=(
                                f"Arrival descent from {tod_wp.effective_alt_ft:.0f} ft at {tod_wp.display_name} "
                                f"allows {t_min:.1f} min ({t_src}) before landing — slightly below the recommended "
                                f"{config.climb_buffer_min_target:.0f}–{config.climb_buffer_max_target:.0f} min buffer."
                            ),
                            wp_index=tod_idx,
                            lat=tod_wp.lat,
                            lon=tod_wp.lon,
                            alt_ft=tod_wp.effective_alt_ft,
                            recommendation=(
                                f"Verify descent profile or move TOD waypoint back to "
                                f"{config.climb_buffer_min_target:.0f}–{config.climb_buffer_max_target:.0f} min from {arr.display_name}."
                            ),
                            details={"elapsed_min": round(t_min, 1), "time_source": t_src},
                        )
                    )
                elif t_min > config.climb_buffer_max_target * 1.5 and tod_idx == len(plan.waypoints) - 2:
                    findings.append(
                        Finding(
                            check_id="airport",
                            severity=Severity.INFO,
                            code="DESCENT_BUFFER_NO_INTERMEDIATE_TOD",
                            message=(
                                f"Last cruise waypoint before arrival ({tod_wp.display_name}) is {t_min:.1f} min ({t_src}) out; "
                                f"consider adding a dedicated TOD waypoint around "
                                f"{config.climb_buffer_min_target:.0f}–{config.climb_buffer_max_target:.0f} min before landing."
                            ),
                            wp_index=tod_idx,
                            lat=tod_wp.lat,
                            lon=tod_wp.lon,
                            alt_ft=tod_wp.effective_alt_ft,
                        )
                    )

    # 3. Total flight duration & distance feasibility checks
    total_min = plan.total_time_min
    time_src = "UTC"
    if total_min is None:
        est_min, time_src = _estimate_elapsed_min(plan, 0, len(plan.waypoints) - 1, platform, bridge)
        total_min = est_min

    if total_min is not None:
        total_hr = total_min / 60.0
        ctx = f"{plan.campaign or ''} {plan.name or ''} {plan.source_path or ''}".lower()
        is_nurture = "nurture" in ctx

        max_hr = config.max_flight_hours if config.max_flight_hours is not None else (12.0 if is_nurture else None)
        warn_hr = config.warn_flight_hours if config.warn_flight_hours is not None else (11.4 if is_nurture else None)

        if max_hr is not None and total_hr > max_hr:
            findings.append(
                Finding(
                    check_id="airport",
                    severity=Severity.ERROR,
                    code="FLIGHT_DURATION_EXCEEDS_MAX",
                    message=(
                        f"Total flight duration ({total_hr:.2f} hr, {time_src}) exceeds the "
                        f"{max_hr:.1f} hr maximum limit{' for NURTURE' if is_nurture else ''}."
                    ),
                    recommendation=f"Shorten route to <= {max_hr:.1f} hr (and ideally <= {warn_hr or max_hr:.1f} hr).",
                    details={"total_hours": round(total_hr, 2), "max_hours": max_hr},
                )
            )
        elif warn_hr is not None and total_hr > warn_hr:
            findings.append(
                Finding(
                    check_id="airport",
                    severity=Severity.WARNING,
                    code="FLIGHT_DURATION_NEAR_MAX",
                    message=(
                        f"Total flight duration ({total_hr:.2f} hr, {time_src}) exceeds the "
                        f"{warn_hr:.1f} hr warning threshold{' (12.0 hr NURTURE max)' if is_nurture else ''}."
                    ),
                    recommendation="Verify crew duty day, winds, and reserve margins.",
                    details={"total_hours": round(total_hr, 2), "warn_hours": warn_hr},
                )
            )

        # Goose Bay (CYYR) or Mather (KMHR) 8-hour warning
        def _is_base(wp: Waypoint, codes: set[str], ref_lat: float, ref_lon: float) -> bool:
            nm = (wp.name or "").strip().upper()
            cm = (wp.comments or "").strip().upper()
            if any(c in nm or c in cm for c in codes):
                return True
            return bridge.spherical_dist_nm(wp.lat, wp.lon, ref_lat, ref_lon) <= 15.0

        base_hits: List[str] = []
        if _is_base(dep, {"CYYR", "YYR", "GOOSE"}, 53.3192, -60.4258) or _is_base(arr, {"CYYR", "YYR", "GOOSE"}, 53.3192, -60.4258):
            base_hits.append("Goose Bay (CYYR)")
        if _is_base(dep, {"KMHR", "MHR", "MATHER"}, 38.5553, -121.2972) or _is_base(arr, {"KMHR", "MHR", "MATHER"}, 38.5553, -121.2972):
            base_hits.append("Mather (KMHR)")

        if base_hits and total_hr >= config.base_warn_hours:
            findings.append(
                Finding(
                    check_id="airport",
                    severity=Severity.WARNING,
                    code="FLIGHT_DURATION_BASE_LIMIT",
                    message=(
                        f"Flight operating from {', '.join(base_hits)} has duration {total_hr:.2f} hr "
                        f"(>= {config.base_warn_hours:.1f} hr base warning threshold)."
                    ),
                    recommendation="Confirm base operational / crew / fuel limits for >= 8 hr flights from this airfield.",
                    details={"bases": base_hits, "total_hours": round(total_hr, 2)},
                )
            )

    if config.max_flight_dist_nm is not None and plan.total_dist_nm > config.max_flight_dist_nm:
        findings.append(
            Finding(
                check_id="airport",
                severity=Severity.ERROR,
                code="FLIGHT_DIST_EXCEEDS_MAX",
                message=(
                    f"Total flight distance ({plan.total_dist_nm:.1f} NM) exceeds maximum feasible "
                    f"range ({config.max_flight_dist_nm:.1f} NM)."
                ),
                recommendation="Reduce total track distance or plan a fuel stop.",
            )
        )

    # 4. Takeoff (< 06:00 local) and landing (> 22:00 local) curfew warnings
    def _local_hour(wp: Waypoint) -> Optional[float]:
        if wp.local_hours is not None:
            return wp.local_hours
        if wp.utc_hours is not None and plan.utc_offset_hours is not None:
            return wp.utc_hours + plan.utc_offset_hours
        return None

    def _fmt_hhmm(h: float) -> str:
        tod = h % 24.0
        hh = int(tod)
        mm = int(round((tod - hh) * 60.0))
        if mm == 60:
            hh = (hh + 1) % 24
            mm = 0
        return f"{hh:02d}:{mm:02d}"

    dep_loc = _local_hour(dep)
    if dep_loc is not None:
        dep_tod = dep_loc % 24.0
        if dep_tod < config.earliest_takeoff_local_hour:
            findings.append(
                Finding(
                    check_id="airport",
                    severity=Severity.WARNING,
                    code="TAKEOFF_BEFORE_CURFEW",
                    message=(
                        f"Takeoff from {dep.display_name} at {_fmt_hhmm(dep_loc)} local is before "
                        f"{_fmt_hhmm(config.earliest_takeoff_local_hour)} AM."
                    ),
                    wp_index=dep.index,
                    lat=dep.lat,
                    lon=dep.lon,
                    recommendation="Verify airfield hours, noise curfew, and early crew show time.",
                    details={"local_hour": round(dep_tod, 2)},
                )
            )

    arr_loc = _local_hour(arr)
    if arr_loc is not None:
        arr_tod = arr_loc % 24.0
        if arr_loc > config.latest_landing_local_hour or arr_tod > config.latest_landing_local_hour or arr_tod < config.earliest_takeoff_local_hour:
            findings.append(
                Finding(
                    check_id="airport",
                    severity=Severity.WARNING,
                    code="LANDING_AFTER_CURFEW",
                    message=(
                        f"Landing at {arr.display_name} at {_fmt_hhmm(arr_loc)} local is after "
                        f"{_fmt_hhmm(config.latest_landing_local_hour)} (10:00 PM)."
                    ),
                    wp_index=arr.index,
                    lat=arr.lat,
                    lon=arr.lon,
                    recommendation="Verify airfield hours, night landing curfew, and crew duty limits.",
                    details={"local_hour": round(arr_tod, 2)},
                )
            )

    return findings
