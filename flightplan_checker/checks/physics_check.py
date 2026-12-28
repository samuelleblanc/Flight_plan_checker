"""Flight physics, UTC monotonicity, speed envelope, climb/descent rate, and turn-leg checks."""

from __future__ import annotations

from typing import List, Optional

from ..models import CheckConfig, Finding, FlightPlan, PlatformProfile, Severity
from ..movinglines_bridge import MovingLinesBridge


def _max_climb_fpm(profile: Optional[PlatformProfile], alt_avg_m: float, factor: float) -> float:
    if profile and profile.climb_vert_speed_ms:
        vs = profile.climb_vert_speed_ms
        if (
            profile.alt_for_variable_vert_speed_m is not None
            and alt_avg_m > profile.alt_for_variable_vert_speed_m
            and profile.vert_speed_base_ms is not None
            and profile.vert_speed_per_alt is not None
        ):
            vs = max(vs, profile.vert_speed_base_ms - profile.vert_speed_per_alt * alt_avg_m)
        return abs(vs) * 196.8504 * factor
    return 3000.0 * factor


def _max_descent_fpm(profile: Optional[PlatformProfile], factor: float) -> float:
    if profile and profile.descent_vert_speed_ms:
        return abs(profile.descent_vert_speed_ms) * 196.8504 * factor
    return 3500.0 * factor


def run_physics_check(
    plan: FlightPlan,
    config: CheckConfig,
    platform: Optional[PlatformProfile],
    bridge: MovingLinesBridge,
) -> List[Finding]:
    """Validate UTC monotonicity, climb/descent rates, leg speeds, and turn spacing."""
    findings: List[Finding] = []
    max_spd_kts = (
        platform.max_speed_kts * config.max_speed_factor
        if platform and platform.max_speed_kts
        else 550.0
    )

    for leg in plan.legs:
        # 1. UTC monotonicity check
        if leg.start.utc_hours is not None and leg.end.utc_hours is not None:
            dt_min = (leg.end.utc_hours - leg.start.utc_hours) * 60.0
            if dt_min < -0.1:
                midnight_note = " (looks like an unadjusted UTC midnight rollover)" if dt_min < -600 else ""
                findings.append(
                    Finding(
                        check_id="physics",
                        severity=Severity.ERROR,
                        code="TIME_NON_MONOTONIC",
                        message=(
                            f"Leg {leg.index + 1} ({leg.start.display_name} → {leg.end.display_name}) has "
                            f"backwards UTC time ({leg.start.utc_hours:.2f}h → {leg.end.utc_hours:.2f}h, "
                            f"{dt_min:.1f} min){midnight_note}."
                        ),
                        leg_index=leg.index,
                        lat=leg.end.lat,
                        lon=leg.end.lon,
                        recommendation="Verify waypoint ordering and UTC times (use >24:00 or explicit dates across midnight).",
                    )
                )

        # 2. Speed envelope check
        if leg.ground_speed_kts is not None and leg.dist_nm >= 0.5:
            # Skip speed-too-slow when holding/delay is explicitly noted
            has_delay = (leg.end.delay_min or 0.0) > 0.0
            if leg.ground_speed_kts > max_spd_kts:
                findings.append(
                    Finding(
                        check_id="physics",
                        severity=Severity.WARNING,
                        code="SPEED_EXCEEDS_ENVELOPE",
                        message=(
                            f"Leg {leg.index + 1} ({leg.start.display_name} → {leg.end.display_name}) implies "
                            f"{leg.ground_speed_kts:.0f} kts, exceeding platform limit (~{max_spd_kts:.0f} kts)."
                        ),
                        leg_index=leg.index,
                        lat=0.5 * (leg.start.lat + leg.end.lat),
                        lon=0.5 * (leg.start.lon + leg.end.lon),
                        recommendation="Check leg timing, distance, or aircraft platform selection.",
                    )
                )
            elif leg.ground_speed_kts < config.min_speed_kts and not has_delay:
                findings.append(
                    Finding(
                        check_id="physics",
                        severity=Severity.WARNING,
                        code="SPEED_TOO_LOW",
                        message=(
                            f"Leg {leg.index + 1} ({leg.start.display_name} → {leg.end.display_name}) implies "
                            f"very low speed ({leg.ground_speed_kts:.0f} kts) with no delay/hold recorded."
                        ),
                        leg_index=leg.index,
                        lat=0.5 * (leg.start.lat + leg.end.lat),
                        lon=0.5 * (leg.start.lon + leg.end.lon),
                        recommendation="Add hold/orbit delay time in delayT [min] or verify UTC timestamps.",
                    )
                )

        # 3. Climb / descent rate & minimum climb-time check
        if leg.alt_start_ft is not None and leg.alt_end_ft is not None:
            alt_diff_ft = leg.alt_end_ft - leg.alt_start_ft
            alt_avg_m = 0.5 * (leg.alt_start_ft + leg.alt_end_ft) / 3.28084
            if leg.climb_rate_fpm is not None and abs(alt_diff_ft) >= 500.0:
                if alt_diff_ft > 0:
                    lim = _max_climb_fpm(platform, alt_avg_m, config.max_climb_fpm_factor)
                    if leg.climb_rate_fpm > lim:
                        findings.append(
                            Finding(
                                check_id="physics",
                                severity=Severity.WARNING,
                                code="CLIMB_RATE_EXCESSIVE",
                                message=(
                                    f"Leg {leg.index + 1} ({leg.start.display_name} → {leg.end.display_name}) requires "
                                    f"+{leg.climb_rate_fpm:.0f} fpm climb (limit ~{lim:.0f} fpm for "
                                    f"{platform.platform if platform else 'default'})."
                                ),
                                leg_index=leg.index,
                                lat=leg.end.lat,
                                lon=leg.end.lon,
                                alt_ft=leg.alt_end_ft,
                                recommendation="Extend leg distance/time or insert an intermediate step-climb waypoint.",
                            )
                        )
                else:
                    lim = _max_descent_fpm(platform, config.max_climb_fpm_factor)
                    if abs(leg.climb_rate_fpm) > lim:
                        findings.append(
                            Finding(
                                check_id="physics",
                                severity=Severity.WARNING,
                                code="DESCENT_RATE_EXCESSIVE",
                                message=(
                                    f"Leg {leg.index + 1} ({leg.start.display_name} → {leg.end.display_name}) requires "
                                    f"{leg.climb_rate_fpm:.0f} fpm descent (limit ~-{lim:.0f} fpm for "
                                    f"{platform.platform if platform else 'default'})."
                                ),
                                leg_index=leg.index,
                                lat=leg.end.lat,
                                lon=leg.end.lon,
                                alt_ft=leg.alt_end_ft,
                                recommendation="Start descent earlier (add a Top-of-Descent waypoint) or reduce altitude drop.",
                            )
                        )

            # Check if leg is shorter than platform climb/descent time (requires spiral maneuver)
            if abs(alt_diff_ft) >= 1500.0 and leg.dist_nm >= 0.5:
                est_climb_min = bridge.calc_climb_time_min(
                    leg.alt_start_ft / 3.28084,
                    leg.alt_end_ft / 3.28084,
                    profile=platform,
                )
                spd_ms = bridge.expected_speed_ms(alt_avg_m, profile=platform) or (
                    (leg.ground_speed_kts / 1.94384449246) if leg.ground_speed_kts else 130.0
                )
                cruise_time_min = (leg.dist_km / max(spd_ms / 1000.0, 0.02)) / 60.0
                if est_climb_min > cruise_time_min * 1.25 and (leg.dt_min is None or leg.dt_min < est_climb_min * 0.9):
                    findings.append(
                        Finding(
                            check_id="physics",
                            severity=Severity.WARNING,
                            code="LEG_TOO_SHORT_FOR_CLIMB",
                            message=(
                                f"Leg {leg.index + 1} ({leg.dist_nm:.1f} NM) may be too short for a "
                                f"{alt_diff_ft:+.0f} ft altitude change (est. {est_climb_min:.1f} min climb/descent "
                                f"vs ~{cruise_time_min:.1f} min straight-line flight)."
                            ),
                            leg_index=leg.index,
                            lat=leg.end.lat,
                            lon=leg.end.lon,
                            alt_ft=leg.alt_end_ft,
                            recommendation="Expect a spiral climb/descent or lengthen the leg distance.",
                        )
                    )

        # 4. Short leg vs turn radius (for significant heading changes)
        if leg.index > 0 and leg.dist_nm > 0.05:
            prev_leg = plan.legs[leg.index - 1]
            turn_deg = abs(((leg.bearing_deg - prev_leg.end_bearing_deg) + 180.0) % 360.0 - 180.0)
            if turn_deg > 45.0:
                spd_ms = (
                    (leg.ground_speed_kts / 1.94384449246)
                    if leg.ground_speed_kts
                    else (bridge.expected_speed_ms(1000.0, profile=platform) or 130.0)
                )
                rot_dps = max(0.5, bridge.rate_of_turn_deg_per_min(spd_ms, profile=platform))
                turn_radius_km = (spd_ms / (rot_dps * 3.14159265 / 180.0)) / 1000.0
                turn_radius_nm = turn_radius_km / 1.852
                min_leg_nm = turn_radius_nm * config.min_leg_turn_factor
                if leg.dist_nm < min_leg_nm:
                    findings.append(
                        Finding(
                            check_id="physics",
                            severity=Severity.WARNING,
                            code="LEG_TOO_SHORT_FOR_TURN",
                            message=(
                                f"Leg {leg.index + 1} ({leg.dist_nm:.1f} NM) follows a {turn_deg:.0f}° turn at "
                                f"{leg.start.display_name} and is shorter than the estimated turn radius (~{turn_radius_nm:.1f} NM)."
                            ),
                            leg_index=leg.index,
                            wp_index=leg.start.index,
                            lat=leg.start.lat,
                            lon=leg.start.lon,
                            recommendation="Increase leg length or mark turn type explicitly (e.g., Flyby / 90-270) in moving_lines.",
                        )
                    )

        # 5. Long leg check (~1 hr / ~450 NM waypoint spacing & great-circle reminder)
        too_far = leg.dist_nm > config.max_leg_dist_nm
        too_long = leg.dt_min is not None and leg.dt_min > config.max_leg_time_min
        if too_far or too_long:
            time_str = f", {leg.dt_min:.0f} min" if leg.dt_min is not None else ""
            findings.append(
                Finding(
                    check_id="physics",
                    severity=Severity.WARNING,
                    code="LEG_TOO_LONG",
                    message=(
                        f"Leg {leg.index + 1} ({leg.start.display_name} → {leg.end.display_name}) is "
                        f"{leg.dist_nm:.1f} NM{time_str} — exceeds ~1 hr / ~{config.max_leg_dist_nm:.0f} NM waypoint spacing guidance."
                    ),
                    leg_index=leg.index,
                    lat=0.5 * (leg.start.lat + leg.end.lat),
                    lon=0.5 * (leg.start.lon + leg.end.lon),
                    recommendation=(
                        "Add intermediate waypoints roughly every ~450 NM / 1 hr (aircraft flies great-circle "
                        "routing between points; add closer points if a specific track is required)."
                    ),
                    details={"dist_nm": round(leg.dist_nm, 1), "dt_min": round(leg.dt_min, 1) if leg.dt_min is not None else None},
                )
            )

    return findings
