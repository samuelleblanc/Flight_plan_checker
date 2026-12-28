"""Data models for flight plans, airspace, FIRs, findings, and check reports."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple


class Severity(str, Enum):
    """Severity level for flight plan check findings."""

    ERROR = "ERROR"
    WARNING = "WARNING"
    INFO = "INFO"


@dataclass
class Waypoint:
    """Single waypoint along a research flight plan."""

    index: int
    lat: float  # [deg]
    lon: float  # [deg]
    wp_number: Optional[int] = None
    name: str = ""
    alt_m: Optional[float] = None  # [m]
    alt_kft: Optional[float] = None  # [kft]
    speed_ms: Optional[float] = None  # [m/s]
    speed_kts: Optional[float] = None  # [kts]
    delay_min: float = 0.0  # [min]
    utc_hours: Optional[float] = None  # [decimal hours]
    local_hours: Optional[float] = None  # [decimal hours]
    leg_time_min: Optional[float] = None  # [min]
    cum_time_min: Optional[float] = None  # [min]
    dist_km: Optional[float] = None  # [km]
    dist_nm: Optional[float] = None  # [NM]
    cum_dist_nm: Optional[float] = None  # [NM]
    bearing_deg: Optional[float] = None  # [deg]
    climb_time_min: Optional[float] = None  # [min]
    turn_type: str = ""
    turn_time_min: Optional[float] = None  # [min]
    headwind_kts: Optional[float] = None  # [kts]
    comments: str = ""
    raw_lat_str: str = ""
    raw_lon_str: str = ""
    raw_extra: Dict[str, Any] = field(default_factory=dict)

    @property
    def effective_alt_ft(self) -> Optional[float]:
        """Return waypoint altitude in feet MSL."""
        if self.alt_kft is not None:
            return self.alt_kft * 1000.0
        if self.alt_m is not None:
            return self.alt_m * 3.28084
        return None

    @property
    def effective_alt_m(self) -> Optional[float]:
        """Return waypoint altitude in meters MSL."""
        if self.alt_m is not None:
            return self.alt_m
        if self.alt_kft is not None:
            return self.alt_kft * 1000.0 / 3.28084
        return None

    @property
    def effective_speed_kts(self) -> Optional[float]:
        """Return waypoint speed in knots."""
        if self.speed_kts is not None:
            return self.speed_kts
        if self.speed_ms is not None:
            return self.speed_ms * 1.94384449246
        return None

    @property
    def display_name(self) -> str:
        """Human-readable label for reporting."""
        if self.name and self.name.strip():
            return self.name.strip()
        if self.wp_number is not None:
            return f"WP{self.wp_number:02d}"
        return f"WP{self.index + 1:02d}"


@dataclass
class FlightLeg:
    """Computed segment between two consecutive waypoints."""

    index: int  # 0-based index of the leg (from wp[index] to wp[index+1])
    start: Waypoint
    end: Waypoint
    dist_km: float
    dist_nm: float
    bearing_deg: float  # initial great-circle bearing [deg]
    end_bearing_deg: float  # arrival bearing [deg]
    alt_start_ft: Optional[float] = None
    alt_end_ft: Optional[float] = None
    dt_min: Optional[float] = None  # elapsed UTC time [min]
    ground_speed_kts: Optional[float] = None
    climb_rate_fpm: Optional[float] = None

    @property
    def alt_min_ft(self) -> Optional[float]:
        vals = [v for v in (self.alt_start_ft, self.alt_end_ft) if v is not None]
        return min(vals) if vals else None

    @property
    def alt_max_ft(self) -> Optional[float]:
        vals = [v for v in (self.alt_start_ft, self.alt_end_ft) if v is not None]
        return max(vals) if vals else None


@dataclass
class PlatformProfile:
    """Aircraft performance parameters loaded from moving_lines platform.txt."""

    platform: str
    names: List[str] = field(default_factory=list)
    max_alt_m: Optional[float] = None
    base_speed_ms: Optional[float] = None
    speed_per_alt: Optional[float] = None
    max_speed_ms: Optional[float] = None
    max_speed_alt_m: Optional[float] = None
    descent_speed_decrease_ms: float = 0.0
    climb_vert_speed_ms: Optional[float] = None
    descent_vert_speed_ms: Optional[float] = None
    alt_for_variable_vert_speed_m: Optional[float] = None
    vert_speed_base_ms: Optional[float] = None
    vert_speed_per_alt: Optional[float] = None
    rate_of_turn_dps: Optional[float] = None
    turn_bank_angle_deg: float = 20.0
    atc_altitude_rule: bool = False
    preferred_file_format: List[str] = field(default_factory=list)
    pilot_format: str = "DD MM"
    raw: Dict[str, Any] = field(default_factory=dict)

    @property
    def max_alt_ft(self) -> Optional[float]:
        return self.max_alt_m * 3.28084 if self.max_alt_m is not None else None

    @property
    def max_speed_kts(self) -> Optional[float]:
        return self.max_speed_ms * 1.94384449246 if self.max_speed_ms is not None else None


@dataclass
class SpecialPoint:
    """Annotation/special point from moving_lines Special_points tab or KML Annotations."""

    label: str
    sp_type: str  # "drop_sonde", "free_form", "polygon"
    lat: float
    lon: float
    aircraft_tab: str = ""
    cum_time_min: Optional[float] = None
    leg_time_min: Optional[float] = None
    leg_dist_km: Optional[float] = None
    comment: str = ""
    nearest_wp: str = ""
    nearest_wp_dist_km: Optional[float] = None


@dataclass
class FlightPlan:
    """Normalized flight plan loaded from Excel or KML/KMZ."""

    name: str
    source_path: str
    source_format: str  # "excel", "kml", "kmz"
    waypoints: List[Waypoint]
    legs: List[FlightLeg] = field(default_factory=list)
    special_points: List[SpecialPoint] = field(default_factory=list)
    date_str: Optional[str] = None
    campaign: Optional[str] = None
    utc_offset_hours: Optional[float] = None
    platform_name: Optional[str] = None
    sheet_name: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    @property
    def total_dist_nm(self) -> float:
        return sum(leg.dist_nm for leg in self.legs)

    @property
    def total_dist_km(self) -> float:
        return sum(leg.dist_km for leg in self.legs)

    @property
    def total_time_min(self) -> Optional[float]:
        times = [w.utc_hours for w in self.waypoints if w.utc_hours is not None]
        if len(times) >= 2:
            return (times[-1] - times[0]) * 60.0
        leg_dts = [leg.dt_min for leg in self.legs if leg.dt_min is not None]
        if leg_dts:
            return sum(leg_dts)
        return None

    @property
    def max_alt_ft(self) -> Optional[float]:
        alts = [w.effective_alt_ft for w in self.waypoints if w.effective_alt_ft is not None]
        return max(alts) if alts else None


@dataclass
class FIRZone:
    """Flight Information Region boundary polygon."""

    code: str  # ICAO identifier e.g. "KZOA"
    name: str  # e.g. "Oakland Oceanic"
    geometry: Any  # Shapely Polygon / MultiPolygon
    source: str = "firs.kmz"


@dataclass
class AirspaceZone:
    """Restricted, Warning, Prohibited, Alert, MOA, or custom airspace zone."""

    name: str
    airspace_type: str  # "R", "W", "P", "A", "M", "CYR", "CYD", "CYA", "CUSTOM", etc.
    geometry: Any  # Shapely Polygon / MultiPolygon
    lower_ft: Optional[float] = None  # None means unknown/surface-assumed
    upper_ft: Optional[float] = None  # None means unknown/unlimited-assumed
    lower_raw: str = ""
    upper_raw: str = ""
    lower_ref: str = "MSL"  # "MSL", "AGL", "FL", "GND"
    upper_ref: str = "MSL"
    status: str = "PUBLISHED"  # "ACTIVE", "SCHEDULED", "UNDEFINED", "PUBLISHED"
    controlling_agency: str = ""
    source: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)

    @property
    def is_hard_hazard(self) -> bool:
        return self.airspace_type.upper() in {"R", "P", "CYR"}

    @property
    def is_warning_or_danger(self) -> bool:
        return self.airspace_type.upper() in {"W", "CYD", "D"}

    def overlaps_altitude(self, alt_min_ft: Optional[float], alt_max_ft: Optional[float], buffer_ft: float = 0.0) -> bool:
        """Return True if the flight altitude band overlaps this airspace's vertical bounds."""
        if alt_min_ft is None and alt_max_ft is None:
            return True  # conservative when flight altitude is unknown
        f_lo = alt_min_ft if alt_min_ft is not None else alt_max_ft
        f_hi = alt_max_ft if alt_max_ft is not None else alt_min_ft
        a_lo = self.lower_ft if self.lower_ft is not None else float("-inf")
        a_hi = self.upper_ft if self.upper_ft is not None else float("inf")
        return (f_hi + buffer_ft) >= a_lo and (f_lo - buffer_ft) <= a_hi

    def altitude_summary(self) -> str:
        lo = self.lower_raw or (f"{int(round(self.lower_ft))} ft" if self.lower_ft is not None else "SFC")
        hi = self.upper_raw or (f"{int(round(self.upper_ft))} ft" if self.upper_ft is not None else "UNL")
        return f"{lo} – {hi}"


@dataclass
class FIRCrossing:
    """Recorded FIR boundary entry/exit intersection along a flight leg."""

    leg_index: int
    lat: float
    lon: float
    from_fir: Optional[str]
    to_fir: Optional[str]
    direction: str  # "ENTER", "EXIT", "CROSS"
    nearest_wp_index: Optional[int] = None
    nearest_wp_name: str = ""
    nearest_wp_dist_nm: Optional[float] = None
    has_named_waypoint: bool = False
    is_published_fix: Optional[bool] = None
    suggested_fix: Optional[Tuple[str, float, float, float]] = None  # (ident, lat, lon, dist_nm)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class Finding:
    """Single validation issue or informational message emitted by a check."""

    check_id: str
    severity: Severity
    code: str
    message: str
    leg_index: Optional[int] = None
    wp_index: Optional[int] = None
    lat: Optional[float] = None
    lon: Optional[float] = None
    alt_ft: Optional[float] = None
    recommendation: str = ""
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["severity"] = self.severity.value
        return d


@dataclass
class CheckConfig:
    """Runtime configuration for flight plan validation."""

    fir_wp_tolerance_nm: float = 5.0
    use_faacifp: bool = True
    faacifp_path: Optional[str] = None
    check_published_fixes: bool = True
    use_live_sua: bool = False
    sua_cache_path: Optional[str] = None
    sua_lookahead_hours: float = 120.0
    include_moa_alert: bool = True
    include_canadian: bool = True
    local_airspace_paths: List[str] = field(default_factory=list)
    airspace_alt_buffer_ft: float = 0.0
    airspace_lateral_buffer_nm: float = 0.0
    alt_rule_tolerance_ft: float = 250.0
    alt_rule_min_ft: float = 3000.0
    force_atc_alt_rule: Optional[bool] = None
    airport_alt_tolerance_ft: float = 500.0
    climb_buffer_min_low: float = 15.0  # minimum reasonable climb/descent window [min]
    climb_buffer_min_target: float = 20.0  # target minimum waypoint spacing from airport [min]
    climb_buffer_max_target: float = 30.0  # upper bound of recommended climb/descent window [min]
    climb_cruise_alt_threshold_ft: float = 3000.0  # minimum AGL/MSL jump triggering climb-buffer check
    departure_alt_ft: Optional[float] = None
    arrival_alt_ft: Optional[float] = None
    platform_override: Optional[str] = None
    enabled_checks: Optional[List[str]] = None
    disabled_checks: List[str] = field(default_factory=list)
    max_climb_fpm_factor: float = 1.25  # margin above platform climb rate
    max_speed_factor: float = 1.15  # margin above platform max speed
    min_speed_kts: float = 60.0
    min_leg_turn_factor: float = 1.0
    max_leg_dist_nm: float = 450.0  # ~1 hr cruise leg guidance
    max_leg_time_min: float = 65.0
    canadian_min_alt_ft: float = 29000.0  # Transport Canada ADS-B lower limit (FL290)
    nat_ops: bool = False
    nat_min_alt_ft: float = 43000.0  # NAT operations FL430
    check_coord_rounding: bool = True
    coord_minute_tol_arcmin: float = 0.02
    forbid_cardinal_h_prefix: bool = True
    prior_waypoint_names: List[str] = field(default_factory=list)
    dropsonde_kmz_path: Optional[str] = None
    dropsonde_file: Optional[str] = None
    greenland_coast_buffer_nm: float = 15.0
    max_flight_hours: Optional[float] = None
    warn_flight_hours: Optional[float] = None
    max_flight_dist_nm: Optional[float] = None
    base_warn_hours: float = 8.0
    earliest_takeoff_local_hour: float = 6.0
    latest_landing_local_hour: float = 22.0
    movinglines_dir: Optional[str] = None


@dataclass
class CheckReport:
    """Complete validation output for a single FlightPlan."""

    flight_plan: FlightPlan
    platform: Optional[PlatformProfile]
    findings: List[Finding] = field(default_factory=list)
    fir_crossings: List[FIRCrossing] = field(default_factory=list)
    intersected_airspaces: List[AirspaceZone] = field(default_factory=list)
    checked_firs: List[FIRZone] = field(default_factory=list)
    nearby_airspaces: List[AirspaceZone] = field(default_factory=list)
    checks_run: List[str] = field(default_factory=list)
    data_sources: Dict[str, str] = field(default_factory=dict)
    timestamp_utc: str = ""

    @property
    def error_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == Severity.ERROR)

    @property
    def warning_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == Severity.WARNING)

    @property
    def info_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == Severity.INFO)

    @property
    def status(self) -> str:
        if self.error_count > 0:
            return "FAIL"
        if self.warning_count > 0:
            return "PASS_WITH_WARNINGS"
        return "PASS"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status,
            "timestamp_utc": self.timestamp_utc,
            "summary": {
                "errors": self.error_count,
                "warnings": self.warning_count,
                "info": self.info_count,
                "fir_crossings": len(self.fir_crossings),
                "intersected_airspaces": len(self.intersected_airspaces),
                "checks_run": self.checks_run,
            },
            "flight_plan": {
                "name": self.flight_plan.name,
                "source_path": self.flight_plan.source_path,
                "source_format": self.flight_plan.source_format,
                "sheet_name": self.flight_plan.sheet_name,
                "date_str": self.flight_plan.date_str,
                "campaign": self.flight_plan.campaign,
                "platform": self.platform.platform if self.platform else self.flight_plan.platform_name,
                "waypoint_count": len(self.flight_plan.waypoints),
                "leg_count": len(self.flight_plan.legs),
                "total_dist_nm": round(self.flight_plan.total_dist_nm, 2),
                "total_dist_km": round(self.flight_plan.total_dist_km, 2),
                "total_time_min": round(self.flight_plan.total_time_min, 2) if self.flight_plan.total_time_min is not None else None,
                "max_alt_ft": round(self.flight_plan.max_alt_ft, 1) if self.flight_plan.max_alt_ft is not None else None,
            },
            "data_sources": self.data_sources,
            "fir_crossings": [c.to_dict() for c in self.fir_crossings],
            "intersected_airspaces": [
                {
                    "name": z.name,
                    "type": z.airspace_type,
                    "lower_ft": z.lower_ft,
                    "upper_ft": z.upper_ft,
                    "altitude": z.altitude_summary(),
                    "status": z.status,
                    "source": z.source,
                }
                for z in self.intersected_airspaces
            ],
            "findings": [f.to_dict() for f in self.findings],
        }
