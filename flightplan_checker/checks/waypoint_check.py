"""Waypoint naming, validity, coordinate bounds, and duplicate checks."""

from __future__ import annotations

import math
import re
from typing import Dict, List

from ..models import CheckConfig, Finding, FlightPlan, Severity
from ..movinglines_bridge import MovingLinesBridge


# Valid FAA/FMS tokens:
# - 1..5 alphanumeric (fixes, VORs, NDBs, 4-char ICAO airports, moving_lines names like P1501)
# - rDME format like INK355016 (3-char VOR + 3-digit radial + 3-digit DME)
# - oceanic lat/lon shorthand like 45N040W, N45W040, 4530N04030W
_VALID_FMS_RE = re.compile(r"^[A-Z0-9]{1,5}$")
_VALID_RDME_RE = re.compile(r"^[A-Z]{2,4}\d{6}$")
_VALID_OCEANIC_RE = re.compile(r"^(?:\d{2,4}[NS]\d{3,5}[EW]|[NS]\d{2,4}[EW]\d{3,5})$")


def run_waypoint_check(
    plan: FlightPlan,
    config: CheckConfig,
    bridge: MovingLinesBridge,
) -> List[Finding]:
    """Validate waypoint coordinates, names, duplicates, and FMS/FAA formatting."""
    findings: List[Finding] = []
    seen_names: Dict[str, int] = {}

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
                    recommendation="Assign a concise 5-character alphanumeric FAA/FMS identifier.",
                )
            )
            continue

        uname = raw_name.upper()
        if _VALID_RDME_RE.match(uname) or _VALID_OCEANIC_RE.match(uname):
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

        # Duplicate name check (allow returning to departure airport at final waypoint)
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
