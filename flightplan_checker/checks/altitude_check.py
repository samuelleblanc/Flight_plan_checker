"""ATC hemispheric odd/even thousand-ft altitude rule checker.

Wraps ``moving_lines`` ``excel_interface.dict_position.atc_snap_alt`` logic and honors
``atc_altitude_rule`` flags from ``platform.txt``.
"""

from __future__ import annotations

from typing import List, Optional

from shapely.geometry import Point
from shapely.strtree import STRtree

from ..models import CheckConfig, FIRZone, Finding, FlightPlan, PlatformProfile, Severity
from ..movinglines_bridge import MovingLinesBridge


_NAT_OCEANIC_FIRS = {"CZQX", "EGGX", "BIRD", "LPPO", "KZWY"}


def run_altitude_check(
    plan: FlightPlan,
    config: CheckConfig,
    platform: Optional[PlatformProfile],
    bridge: MovingLinesBridge,
    firs: Optional[List[FIRZone]] = None,
) -> List[Finding]:
    """Verify cruise leg altitudes comply with hemispheric odd/even, Canadian FL290, and NAT FL430 rules."""
    findings: List[Finding] = []
    if not plan.legs:
        return findings

    # Build FIR index for Canadian (CZ*) & NAT oceanic checks
    fir_tree = STRtree([f.geometry for f in firs]) if firs else None

    def _firs_for_leg(leg) -> List[str]:
        if not firs or fir_tree is None:
            return []
        mid_pt = Point(0.5 * (leg.start.lon + leg.end.lon), 0.5 * (leg.start.lat + leg.end.lat))
        codes: List[str] = []
        for idx in fir_tree.query(mid_pt):
            fz = firs[int(idx)]
            if fz.geometry.contains(mid_pt):
                codes.append(fz.code.upper())
        return codes

    # 1. Canadian airspace FL290 minimum (Transport Canada ADS-B limit) & NAT FL430
    for leg in plan.legs:
        if leg.alt_start_ft is None or leg.alt_end_ft is None:
            continue
        is_level = abs(leg.alt_end_ft - leg.alt_start_ft) <= 500.0
        if not is_level or leg.dist_nm < 10.0:
            continue
        cruise_ft = 0.5 * (leg.alt_start_ft + leg.alt_end_ft)
        leg_firs = _firs_for_leg(leg)

        if any(c.startswith("CZ") for c in leg_firs) and cruise_ft < config.canadian_min_alt_ft - 250.0:
            can_codes = ", ".join(c for c in leg_firs if c.startswith("CZ"))
            findings.append(
                Finding(
                    check_id="altitude",
                    severity=Severity.ERROR,
                    code="CANADIAN_ADSB_MIN_ALT",
                    message=(
                        f"Leg {leg.index + 1} ({leg.start.display_name} → {leg.end.display_name}) cruises at "
                        f"{cruise_ft:.0f} ft inside Canadian airspace ({can_codes}), below the "
                        f"FL{int(config.canadian_min_alt_ft // 100)} ({config.canadian_min_alt_ft:.0f} ft) "
                        f"Transport Canada ADS-B minimum for laser/research ops."
                    ),
                    leg_index=leg.index,
                    lat=0.5 * (leg.start.lat + leg.end.lat),
                    lon=0.5 * (leg.start.lon + leg.end.lon),
                    alt_ft=cruise_ft,
                    recommendation=f"Plan cruise at or above FL{int(config.canadian_min_alt_ft // 100)} ({config.canadian_min_alt_ft:.0f} ft) while in Canadian airspace.",
                    details={"firs": leg_firs, "cruise_ft": round(cruise_ft, 1)},
                )
            )

        in_nat = config.nat_ops or any(c in _NAT_OCEANIC_FIRS for c in leg_firs)
        if in_nat and cruise_ft < config.nat_min_alt_ft - 250.0:
            findings.append(
                Finding(
                    check_id="altitude",
                    severity=Severity.WARNING,
                    code="NAT_ALT_BELOW_FL430",
                    message=(
                        f"Leg {leg.index + 1} ({leg.start.display_name} → {leg.end.display_name}) cruises at "
                        f"{cruise_ft:.0f} ft in NAT operations ({', '.join(leg_firs) or 'NAT'}), below the "
                        f"recommended FL{int(config.nat_min_alt_ft // 100)} ({config.nat_min_alt_ft:.0f} ft) to stay well above the tracks."
                    ),
                    leg_index=leg.index,
                    lat=0.5 * (leg.start.lat + leg.end.lat),
                    lon=0.5 * (leg.start.lon + leg.end.lon),
                    alt_ft=cruise_ft,
                    recommendation=f"Request FL{int(config.nat_min_alt_ft // 100)} ({config.nat_min_alt_ft:.0f} ft) or higher for NAT operations.",
                    details={"firs": leg_firs, "cruise_ft": round(cruise_ft, 1)},
                )
            )

    # 2. ATC hemispheric odd/even thousand-ft rule
    if config.force_atc_alt_rule is not None:
        enforce = config.force_atc_alt_rule
    elif platform is not None:
        enforce = platform.atc_altitude_rule
    else:
        max_alt = plan.max_alt_ft or 0.0
        enforce = max_alt >= 18000.0

    if not enforce:
        findings.append(
            Finding(
                check_id="altitude",
                severity=Severity.INFO,
                code="ALT_RULE_SKIPPED",
                message=(
                    f"ATC hemispheric altitude rule not strictly enforced for platform "
                    f"'{platform.platform if platform else 'unknown'}' (atc_altitude_rule=False)."
                ),
                recommendation="Pass --enforce-alt-rule to force odd/even thousand-ft checks.",
            )
        )
        return findings

    for leg in plan.legs:
        if leg.alt_start_ft is None or leg.alt_end_ft is None:
            continue
        # Only check level cruise legs (skip climbs/descents and very short maneuvering legs)
        if abs(leg.alt_end_ft - leg.alt_start_ft) > 500.0:
            continue
        if leg.dist_nm < 10.0:
            continue
        cruise_ft = 0.5 * (leg.alt_start_ft + leg.alt_end_ft)
        if cruise_ft < config.alt_rule_min_ft:
            continue

        # Standard FAA/ICAO IFR hemispheric rule:
        # 000–179° -> odd thousands (e.g. 23,000, FL250, FL270, FL290)
        # 180–359° -> even thousands (e.g. 24,000, FL260, FL280, FL300)
        # Above FL410 (non-RVSM): 4,000 ft separation (410, 450, 490 east; 430, 470, 510 west)
        brng = leg.bearing_deg % 360.0
        direction = "eastbound" if brng < 180.0 else "westbound"
        if cruise_ft > 41000.0:
            if direction == "eastbound":
                base_k = round((cruise_ft / 1000.0 - 41.0) / 4.0)
                expected_ft = 41000.0 + base_k * 4000.0
            else:
                base_k = round((cruise_ft / 1000.0 - 43.0) / 4.0)
                expected_ft = 43000.0 + base_k * 4000.0
        else:
            expected_ft = bridge.atc_snap_alt_ft(cruise_ft, brng)

        diff = abs(cruise_ft - expected_ft)
        if diff > config.alt_rule_tolerance_ft:
            near_ns = brng < 10.0 or brng > 350.0 or (170.0 < brng < 190.0)
            parity_str = "odd" if direction == "eastbound" else "even"
            ns_note = " (Note: bearing is close to N/S; verify magnetic course vs true bearing!)" if near_ns else ""
            findings.append(
                Finding(
                    check_id="altitude",
                    severity=Severity.WARNING,
                    code="ALT_HEMISPHERIC_RULE",
                    message=(
                        f"Leg {leg.index + 1} ({leg.start.display_name} → {leg.end.display_name}) flies "
                        f"{direction} ({brng:.0f}°T) at {cruise_ft:.0f} ft, which does not match the "
                        f"{parity_str}-thousand-ft IFR rule (nearest compliant: {expected_ft:.0f} ft).{ns_note}"
                    ),
                    leg_index=leg.index,
                    lat=0.5 * (leg.start.lat + leg.end.lat),
                    lon=0.5 * (leg.start.lon + leg.end.lon),
                    alt_ft=cruise_ft,
                    recommendation=f"Adjust cruise altitude to {expected_ft:.0f} ft (FL{int(round(expected_ft / 100)):03d}) or confirm ATC block/exemption.",
                    details={
                        "bearing_deg": round(brng, 1),
                        "direction": direction,
                        "cruise_ft": round(cruise_ft, 1),
                        "expected_ft": round(expected_ft, 1),
                    },
                )
            )

    return findings
