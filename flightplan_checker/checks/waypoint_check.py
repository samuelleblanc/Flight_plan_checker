"""Waypoint naming, validity, coordinate bounds, and duplicate checks."""

from __future__ import annotations

import math
import re
from typing import Dict, List, Optional, Tuple

from ..airspace.faacifp import FAACIFPDatabase
from ..models import CheckConfig, Finding, FlightPlan, Severity
from ..movinglines_bridge import MovingLinesBridge


# Valid FAA/FMS tokens:
# - 1..5 alphanumeric (fixes, VORs, NDBs, 4-char ICAO airports, moving_lines names like P1501)
# - rDME format like INK355016 (3-char VOR + 3-digit radial + 3-digit DME)
# - oceanic lat/lon shorthand like 45N040W, N45W040, 4530N04030W
_VALID_FMS_RE = re.compile(r"^[A-Z0-9]{1,5}$")
_VALID_RDME_RE = re.compile(r"^[A-Z]{2,4}\d{6}$")
_VALID_OCEANIC_RE = re.compile(r"^(?:\d{2,4}[NS]\d{3,5}[EW]|[NS]\d{2,4}[EW]\d{3,5})$")
_FORBIDDEN_INITIAL = {"N", "S", "E", "W", "H"}
_FORBIDDEN_NUMBERED_RE = re.compile(r"^[NSEWH]\d+$")
_LON_DM_NO_LEAD_ZERO_RE = re.compile(r"^[+-]?(\d{1,2})\s+\d{1,2}(?:\.\d+)?$")


def is_forbidden_numbered_waypoint(name: str) -> bool:
    """Return True if ``name`` is a numbered waypoint starting with N, S, E, W, or H (e.g. N1002)."""
    s = (name or "").strip().upper()
    return bool(_FORBIDDEN_NUMBERED_RE.match(s))


def _arcmin_offset(deg: float) -> Tuple[float, float]:
    """Return (offset_from_nearest_whole_min, offset_from_nearest_tenth_min) in arcminutes."""
    total_min = abs(deg) * 60.0
    whole_err = abs(total_min - round(total_min))
    tenth_err = abs(total_min * 10.0 - round(total_min * 10.0)) / 10.0
    return whole_err, tenth_err


def run_waypoint_check(
    plan: FlightPlan,
    config: CheckConfig,
    bridge: MovingLinesBridge,
    faacifp: Optional[FAACIFPDatabase] = None,
) -> List[Finding]:
    """Validate waypoint coordinates, names, duplicates, and pilot formatting rules."""
    findings: List[Finding] = []
    seen_names: Dict[str, int] = {}
    prior_names = {n.strip().upper() for n in config.prior_waypoint_names if n.strip()}

    for i, wp in enumerate(plan.waypoints):
        # Coordinate bounds
        if not (math.isfinite(wp.lat) and math.isfinite(wp.lon)):
            findings.append(
                Finding(
                    check_id="waypoints",
                    severity=Severity.ERROR,
                    code="WP_NON_FINITE_COORD",
                    message=f"Waypoint {wp.display_name} has non-finite coordinates ({wp.lat}, {wp.lon}).",
                    wp_index=i,
                    recommendation="Fix corrupted latitude/longitude values in the flight plan.",
                )
            )
            continue

        if not (-90.0 <= wp.lat <= 90.0) or not (-180.0 <= wp.lon <= 180.0):
            findings.append(
                Finding(
                    check_id="waypoints",
                    severity=Severity.ERROR,
                    code="WP_COORD_OUT_OF_RANGE",
                    message=f"Waypoint {wp.display_name} coordinates ({wp.lat:.4f}, {wp.lon:.4f}) are out of valid bounds.",
                    wp_index=i,
                    lat=wp.lat,
                    lon=wp.lon,
                    recommendation="Ensure latitude is in [-90, 90] and longitude is in [-180, 180].",
                )
            )

        # Leading zero check on string longitude in DDD MM.M format
        if wp.raw_lon_str and _LON_DM_NO_LEAD_ZERO_RE.match(wp.raw_lon_str):
            findings.append(
                Finding(
                    check_id="waypoints",
                    severity=Severity.WARNING,
                    code="WP_LON_MISSING_LEADING_ZERO",
                    message=(
                        f"Waypoint {wp.display_name} longitude '{wp.raw_lon_str}' is missing a leading zero "
                        f"(DDD MM.M format requires 3-digit degrees, e.g. 076 21.6)."
                    ),
                    wp_index=i,
                    lat=wp.lat,
                    lon=wp.lon,
                    recommendation="Format longitudes with leading zeros as DDD MM.M.",
                )
            )

        # Duplicate consecutive coordinates
        if i > 0:
            prev = plan.waypoints[i - 1]
            dist_nm = bridge.spherical_dist_nm(prev.lat, prev.lon, wp.lat, wp.lon)
            if dist_nm < 0.05 and (wp.delay_min or 0.0) <= 0.0:
                findings.append(
                    Finding(
                        check_id="waypoints",
                        severity=Severity.WARNING,
                        code="WP_DUPLICATE_COORD",
                        message=(
                            f"Waypoint {wp.display_name} is within {dist_nm:.3f} NM of previous waypoint "
                            f"{prev.display_name} with no hold/delay time."
                        ),
                        wp_index=i,
                        leg_index=i - 1,
                        lat=wp.lat,
                        lon=wp.lon,
                        recommendation="Remove duplicate waypoint or specify hold/delay time in delayT [min].",
                    )
                )

        # Waypoint name checks
        raw_name = (wp.name or "").strip()
        is_pub_fix = False
        if raw_name and faacifp is not None:
            is_pub_fix = faacifp.is_published_fix(raw_name, near_lat=wp.lat, near_lon=wp.lon, max_dist_nm=5.0)

        # Coordinate rounding check (skip verified published fixes/airports)
        if config.check_coord_rounding and not is_pub_fix:
            lat_w, lat_t = _arcmin_offset(wp.lat)
            lon_w, lon_t = _arcmin_offset(wp.lon)
            tol = config.coord_minute_tol_arcmin
            if lat_t > tol or lon_t > tol:
                findings.append(
                    Finding(
                        check_id="waypoints",
                        severity=Severity.WARNING,
                        code="WP_COORD_NOT_TENTH_MIN",
                        message=(
                            f"Waypoint {wp.display_name} ({wp.lat:.4f}, {wp.lon:.4f}) is not rounded to 0.1 min "
                            f"(DDD MM.M) and will be rounded by pilot/FMS systems."
                        ),
                        wp_index=i,
                        lat=wp.lat,
                        lon=wp.lon,
                        recommendation="Round coordinates to nearest whole minute (DDD MM) or at least 0.1 min (DDD MM.M), or use radial/DME for satellite underflights.",
                    )
                )
            elif lat_w > tol or lon_w > tol:
                findings.append(
                    Finding(
                        check_id="waypoints",
                        severity=Severity.INFO,
                        code="WP_COORD_NOT_WHOLE_MINUTE",
                        message=(
                            f"Waypoint {wp.display_name} is not rounded to the nearest whole minute (DDD MM)."
                        ),
                        wp_index=i,
                        lat=wp.lat,
                        lon=wp.lon,
                        recommendation="Consider rounding to nearest whole minute (DDD MM) for easier ATC coordination unless exact precision is required.",
                    )
                )

        if not raw_name:
            findings.append(
                Finding(
                    check_id="waypoints",
                    severity=Severity.WARNING,
                    code="WP_MISSING_NAME",
                    message=f"Waypoint #{wp.wp_number or i + 1} ({wp.lat:.4f}, {wp.lon:.4f}) has no name.",
                    wp_index=i,
                    lat=wp.lat,
                    lon=wp.lon,
                    recommendation="Assign a concise 5-character alphanumeric FAA/FMS identifier (numbered waypoints must not start with N/S/E/W/H).",
                )
            )
            continue

        uname = raw_name.upper()
        is_special_fmt = bool(_VALID_RDME_RE.match(uname) or _VALID_OCEANIC_RE.match(uname))

        if config.forbid_cardinal_h_prefix and is_forbidden_numbered_waypoint(uname) and not is_pub_fix and not is_special_fmt:
            findings.append(
                Finding(
                    check_id="waypoints",
                    severity=Severity.ERROR,
                    code="WP_FORBIDDEN_INITIAL_LETTER",
                    message=(
                        f"Numbered waypoint name '{raw_name}' starts with '{uname[0]}' — numbered custom waypoints "
                        f"must not begin with cardinal directions (N, S, E, W) or H (fully named waypoints like 'EXACT' are allowed)."
                    ),
                    wp_index=i,
                    lat=wp.lat,
                    lon=wp.lon,
                    recommendation=f"Rename '{raw_name}' so it does not start with N, S, E, W, or H (and keep unique per flight), or use a full non-numbered name.",
                )
            )

        # Check if a custom/alternate name is sitting right on top of a published ATC fix/airport
        if faacifp is not None and not is_pub_fix and not is_special_fmt:
            near_pub = faacifp.nearest_fix(wp.lat, wp.lon, max_dist_nm=1.0)
            if near_pub is not None:
                fx, dist_nm = near_pub
                if fx.ident != uname:
                    findings.append(
                        Finding(
                            check_id="waypoints",
                            severity=Severity.WARNING,
                            code="WP_ALIAS_FOR_PUBLISHED_FIX",
                            message=(
                                f"Waypoint '{raw_name}' is {dist_nm:.2f} NM from published {fx.fix_type} '{fx.ident}' — "
                                f"do not give named ATC waypoints an alternate name."
                            ),
                            wp_index=i,
                            lat=wp.lat,
                            lon=wp.lon,
                            recommendation=f"Use the published identifier '{fx.ident}' directly and annotate it on the routing sheet.",
                            details={"published_ident": fx.ident, "dist_nm": round(dist_nm, 2)},
                        )
                    )

        if is_special_fmt:
            pass  # valid specialized aviation formats
        elif not _VALID_FMS_RE.match(uname):
            if len(uname) > 5 and re.match(r"^[A-Z0-9]+$", uname):
                findings.append(
                    Finding(
                        check_id="waypoints",
                        severity=Severity.WARNING,
                        code="WP_NAME_TOO_LONG",
                        message=(
                            f"Waypoint name '{raw_name}' is {len(uname)} characters (FMS/FAA standard is <= 5)."
                        ),
                        wp_index=i,
                        lat=wp.lat,
                        lon=wp.lon,
                        recommendation="Shorten to <= 5 alphanumeric characters (or valid rDME/oceanic fix).",
                    )
                )
            else:
                findings.append(
                    Finding(
                        check_id="waypoints",
                        severity=Severity.WARNING,
                        code="WP_NAME_INVALID_CHARS",
                        message=(
                            f"Waypoint name '{raw_name}' contains non-alphanumeric characters or invalid FMS formatting."
                        ),
                        wp_index=i,
                        lat=wp.lat,
                        lon=wp.lon,
                        recommendation="Use uppercase alphanumeric characters only (e.g. FIX01, KPMD, INK355016).",
                    )
                )

        # Cross-flight uniqueness check (for custom waypoints, skip airports/published fixes)
        if uname in prior_names and not is_pub_fix:
            findings.append(
                Finding(
                    check_id="waypoints",
                    severity=Severity.WARNING,
                    code="WP_REPEATED_ACROSS_FLIGHTS",
                    message=f"Custom waypoint name '{raw_name}' was already used in a prior flight/sheet.",
                    wp_index=i,
                    lat=wp.lat,
                    lon=wp.lon,
                    recommendation="Use unique custom waypoint names for each flight day.",
                )
            )

        # Duplicate name check within the same flight (allow returning to departure airport at final waypoint)
        if uname in seen_names:
            first_idx = seen_names[uname]
            is_roundtrip_end = first_idx == 0 and i == len(plan.waypoints) - 1
            if not is_roundtrip_end:
                prev_wp = plan.waypoints[first_idx]
                sep_nm = bridge.spherical_dist_nm(prev_wp.lat, prev_wp.lon, wp.lat, wp.lon)
                if sep_nm > 1.0:
                    sev = Severity.ERROR
                    msg = (
                        f"Duplicate waypoint name '{raw_name}' reused at different coordinates "
                        f"({sep_nm:.1f} NM from WP #{prev_wp.wp_number or first_idx + 1})."
                    )
                else:
                    sev = Severity.INFO
                    msg = (
                        f"Waypoint name '{raw_name}' is repeated at the same location "
                        f"(WP #{prev_wp.wp_number or first_idx + 1} and WP #{wp.wp_number or i + 1})."
                    )
                findings.append(
                    Finding(
                        check_id="waypoints",
                        severity=sev,
                        code="WP_DUPLICATE_NAME" if sep_nm > 1.0 else "WP_REPEATED_NAME",
                        message=msg,
                        wp_index=i,
                        lat=wp.lat,
                        lon=wp.lon,
                        recommendation="Use unique names for distinct coordinates to avoid FMS/ForeFlight import errors.",
                    )
                )
        else:
            seen_names[uname] = i

    return findings
