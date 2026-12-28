"""Headless bridge that locates, imports, and wraps samuelleblanc/fp (moving_lines).

Importing ``movinglines`` normally executes ``movinglines/__init__.py``, which pulls in
``ml.py`` / ``gui.py`` (requiring tkinter and often a display) and ``xlwings`` (requiring
live Excel on Windows/macOS).  This module loads only the pure Python helper modules we
need — ``map_utils``, ``flightnav_utils``, ``plot_canadian_airspace``, and helper
functions from ``excel_interface`` — cleanly on any OS without live Excel or a GUI.
"""

from __future__ import annotations

import ast
import importlib.util
import math
import os
import re
import sys
import types
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

from .models import PlatformProfile


_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_DEFAULT_SEARCH_DIRS = [
    _PROJECT_ROOT / "vendor_fp" / "movinglines",
    _PROJECT_ROOT / "vendor" / "fp" / "movinglines",
]

_MODULE_CACHE: Dict[str, types.ModuleType] = {}


def find_movinglines_dir(explicit_dir: Optional[str] = None) -> Optional[Path]:
    """Locate the ``movinglines`` package directory containing map_utils.py and data files."""
    candidates: List[Path] = []
    if explicit_dir:
        p = Path(explicit_dir).expanduser().resolve()
        candidates.extend([p, p / "movinglines"])

    env_dir = os.environ.get("MOVINGLINES_DIR")
    if env_dir:
        p = Path(env_dir).expanduser().resolve()
        candidates.extend([p, p / "movinglines"])

    spec = importlib.util.find_spec("movinglines")
    if spec and spec.submodule_search_locations:
        for loc in spec.submodule_search_locations:
            candidates.append(Path(loc).resolve())

    candidates.extend(_DEFAULT_SEARCH_DIRS)

    for cand in candidates:
        if (cand / "map_utils.py").is_file() and (cand / "excel_interface.py").is_file():
            return cand
    return None


def _ensure_tk_messagebox_stub() -> None:
    """Install a lightweight headless stub for ``tkinter.messagebox`` if unavailable."""
    if "tkinter" in sys.modules and "tkinter.messagebox" in sys.modules:
        return
    try:
        import tkinter  # noqa: F401
        import tkinter.messagebox  # noqa: F401
        return
    except Exception:
        pass

    tk_mod = types.ModuleType("tkinter")
    mb_mod = types.ModuleType("tkinter.messagebox")

    def _warn(title="", message="", **kwargs):
        return None

    mb_mod.showwarning = _warn
    mb_mod.showinfo = _warn
    mb_mod.showerror = _warn
    mb_mod.askyesno = lambda *a, **k: False
    tk_mod.messagebox = mb_mod
    sys.modules.setdefault("tkinter", tk_mod)
    sys.modules.setdefault("tkinter.messagebox", mb_mod)


def _ensure_xlwings_stub() -> None:
    """Install a lightweight headless stub for ``xlwings`` so excel_interface.py imports cleanly."""
    if "xlwings" in sys.modules:
        return
    try:
        import xlwings  # noqa: F401
        return
    except Exception:
        pass

    xw_mod = types.ModuleType("xlwings")

    class _UnavailableRange:
        def __init__(self, *args, **kwargs):
            raise RuntimeError("Live Excel/xlwings is disabled in headless flightplan_checker mode.")

    xw_mod.Range = _UnavailableRange
    xw_mod.Book = _UnavailableRange
    xw_mod.books = types.SimpleNamespace(active=None)
    xw_mod.constants = types.SimpleNamespace(HAlign=types.SimpleNamespace(xlHAlignCenter=0))
    sys.modules.setdefault("xlwings", xw_mod)


def _ensure_excel_interface_stubs() -> None:
    """Stub heavy/plotting-only imports required at top level of excel_interface.py if absent."""
    if "scipy" not in sys.modules:
        try:
            from scipy import interpolate  # noqa: F401
        except Exception:
            sc_mod = types.ModuleType("scipy")
            sc_interp = types.ModuleType("scipy.interpolate")
            sc_mod.interpolate = sc_interp
            sys.modules.setdefault("scipy", sc_mod)
            sys.modules.setdefault("scipy.interpolate", sc_interp)

    if "map_interactive" not in sys.modules:
        mi_mod = types.ModuleType("map_interactive")
        mi_mod.pll = lambda s: float(s)
        sys.modules["map_interactive"] = mi_mod

    if "write_utils" not in sys.modules:
        sys.modules["write_utils"] = types.ModuleType("write_utils")


def _load_submodule(name: str, ml_dir: Path) -> types.ModuleType:
    """Load a moving_lines Python file directly without executing movinglines/__init__.py."""
    cache_key = f"{ml_dir}::{name}"
    if cache_key in _MODULE_CACHE:
        return _MODULE_CACHE[cache_key]

    path = ml_dir / f"{name}.py"
    if not path.is_file():
        raise FileNotFoundError(f"moving_lines module not found: {path}")

    _ensure_tk_messagebox_stub()
    _ensure_xlwings_stub()
    if name == "excel_interface":
        _ensure_excel_interface_stubs()

    # Temporarily add ml_dir so moving_lines' dual-mode intra-package imports resolve.
    ml_dir_str = str(ml_dir)
    added = False
    if ml_dir_str not in sys.path:
        sys.path.insert(0, ml_dir_str)
        added = True
    try:
        spec = importlib.util.spec_from_file_location(f"_movinglines_headless_{name}", path)
        if spec is None or spec.loader is None:
            raise ImportError(f"Unable to load spec for {path}")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _MODULE_CACHE[cache_key] = mod
        # Also register under plain name when flightnav_utils calls `import map_utils`
        if name == "map_utils" and "map_utils" not in sys.modules:
            sys.modules["map_utils"] = mod
        return mod
    finally:
        if added and ml_dir_str in sys.path:
            sys.path.remove(ml_dir_str)


class MovingLinesBridge:
    """Headless wrapper around samuelleblanc/fp (moving_lines) utilities and data files."""

    def __init__(self, movinglines_dir: Optional[str] = None):
        self.ml_dir = find_movinglines_dir(movinglines_dir)
        self._map_utils: Optional[types.ModuleType] = None
        self._flightnav_utils: Optional[types.ModuleType] = None
        self._excel_interface: Optional[types.ModuleType] = None
        self._canadian_kml: Optional[types.ModuleType] = None
        self._platforms: Optional[List[PlatformProfile]] = None

    @property
    def available(self) -> bool:
        return self.ml_dir is not None

    def data_path(self, filename: str) -> Optional[Path]:
        """Return path to a bundled moving_lines data file if present."""
        if not self.ml_dir:
            return None
        p = self.ml_dir / filename
        return p if p.exists() else None

    @property
    def firs_kmz(self) -> Optional[Path]:
        return self.data_path("firs.kmz")

    @property
    def canadian_kmz(self) -> Optional[Path]:
        return self.data_path("Canadian_classF_Airspaces.kmz")

    @property
    def faacifp_path(self) -> Optional[Path]:
        return self.data_path("FAACIFP18")

    @property
    def platform_txt(self) -> Optional[Path]:
        return self.data_path("platform.txt")

    @property
    def labels_txt(self) -> Optional[Path]:
        return self.data_path("labels.txt")

    # ---- Lazy submodule loaders ----

    @property
    def map_utils(self) -> Optional[types.ModuleType]:
        if self._map_utils is None and self.ml_dir:
            self._map_utils = _load_submodule("map_utils", self.ml_dir)
        return self._map_utils

    @property
    def flightnav_utils(self) -> Optional[types.ModuleType]:
        if self._flightnav_utils is None and self.ml_dir:
            # Ensure map_utils is loaded first since nearest_vor_rdme imports it.
            _ = self.map_utils
            self._flightnav_utils = _load_submodule("flightnav_utils", self.ml_dir)
        return self._flightnav_utils

    @property
    def excel_interface(self) -> Optional[types.ModuleType]:
        if self._excel_interface is None and self.ml_dir:
            self._excel_interface = _load_submodule("excel_interface", self.ml_dir)
        return self._excel_interface

    @property
    def canadian_kml(self) -> Optional[types.ModuleType]:
        if self._canadian_kml is None and self.ml_dir:
            self._canadian_kml = _load_submodule("plot_canadian_airspace", self.ml_dir)
        return self._canadian_kml

    # ---- Wrapped geometry & navigation helpers ----

    def spherical_dist_km(self, lat1: float, lon1: float, lat2: float, lon2: float) -> float:
        """Great-circle distance in km (delegates to moving_lines map_utils.spherical_dist)."""
        if abs(lat1 - lat2) < 1e-12 and abs(lon1 - lon2) < 1e-12:
            return 0.0
        mu = self.map_utils
        if mu is not None:
            # Guard floating-point domain error in arccos for nearly identical points.
            try:
                val = float(mu.spherical_dist([lat1, lon1], [lat2, lon2]))
                if math.isfinite(val):
                    return val
            except Exception:
                pass
        # Fallback haversine with same Earth radius (6378.1 km) as map_utils.
        r = 6378.1
        p1, p2 = math.radians(lat1), math.radians(lat2)
        dp = math.radians(lat2 - lat1)
        dl = math.radians(lon2 - lon1)
        a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
        return 2.0 * r * math.asin(min(1.0, math.sqrt(a)))

    def spherical_dist_nm(self, lat1: float, lon1: float, lat2: float, lon2: float) -> float:
        """Great-circle distance in nautical miles."""
        return self.spherical_dist_km(lat1, lon1, lat2, lon2) / 1.852

    def bearing_deg(self, lat1: float, lon1: float, lat2: float, lon2: float) -> float:
        """Initial great-circle bearing in [0, 360) deg (wraps map_utils.bearing)."""
        mu = self.map_utils
        if mu is not None:
            try:
                b = float(mu.bearing([lat1, lon1], [lat2, lon2])) % 360.0
                if math.isfinite(b):
                    return b
            except Exception:
                pass
        p1, p2 = math.radians(lat1), math.radians(lat2)
        dl = math.radians(lon2 - lon1)
        x = math.sin(dl) * math.cos(p2)
        y = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
        return (math.degrees(math.atan2(x, y)) + 360.0) % 360.0

    def atc_snap_alt_m(self, alt_m: float, bearing_deg: float) -> float:
        """Snap altitude [m] to ATC hemispheric odd/even thousand-ft rule.

        Wraps ``excel_interface.dict_position.atc_snap_alt`` directly without spawning
        Excel or xlwings.
        """
        ei = self.excel_interface
        if ei is not None and hasattr(ei.dict_position, "atc_snap_alt"):
            return float(ei.dict_position.atc_snap_alt(None, alt_m, bearing_deg))
        alt_ft = alt_m * 3.28084
        parity = 1 if (bearing_deg % 360.0) < 180.0 else 0
        base = int(alt_ft / 1000.0)
        candidates = [k * 1000 for k in range(base - 1, base + 3) if k > 0 and (k % 2) == parity]
        return min(candidates, key=lambda x: abs(x - alt_ft)) / 3.28084

    def atc_snap_alt_ft(self, alt_ft: float, bearing_deg: float) -> float:
        """Snap altitude [ft] to ATC hemispheric odd/even thousand-ft rule."""
        return round(self.atc_snap_alt_m(alt_ft / 3.28084, bearing_deg) * 3.28084)

    def format_lat_lon(self, lat: float, lon: float, fmt: str = "rDME") -> Tuple[str, str]:
        """Format coordinates using ``excel_interface.format_lat_lon``."""
        ei = self.excel_interface
        if ei is not None and hasattr(ei, "format_lat_lon"):
            return ei.format_lat_lon(lat, lon, format=fmt)
        ns = "N" if lat >= 0 else "S"
        ew = "E" if lon >= 0 else "W"
        la, lo = abs(lat), abs(lon)
        return (
            f"{ns}{int(la):02d}{(la - int(la)) * 60:05.2f}",
            f"{ew}{int(lo):03d}{(lo - int(lo)) * 60:05.2f}",
        )

    def one_line_route(self, wp_names: List[str]) -> str:
        """Format waypoint names as a ForeFlight one-liner via ``excel_interface.one_line_points``."""
        ei = self.excel_interface
        if ei is not None and hasattr(ei, "one_line_points"):
            return ei.one_line_points(None, wpnames=wp_names)
        return " ".join(wp_names)

    def lookup_navaid_loc(self, target_navaid: str, file_path: Optional[str] = None) -> Tuple[Optional[float], Optional[float]]:
        """Wrap ``flightnav_utils.lookup_navaid_loc`` for direct single-fix lookup."""
        fp = file_path or (str(self.faacifp_path) if self.faacifp_path else None)
        if not fp:
            return None, None
        fnu = self.flightnav_utils
        if fnu is not None and hasattr(fnu, "lookup_navaid_loc"):
            return fnu.lookup_navaid_loc(fp, target_navaid)
        return None, None

    def calc_climb_time_min(self, alt0_m: float, alt1_m: float, profile: Optional[PlatformProfile] = None) -> float:
        """Estimate climb/descent duration [min] matching ``excel_interface.dict_position.calc_climb_time``."""
        if abs(alt1_m - alt0_m) < 1e-6:
            return 0.0
        climb = alt1_m > alt0_m
        if profile and profile.climb_vert_speed_ms:
            if climb:
                if (
                    profile.alt_for_variable_vert_speed_m is not None
                    and alt1_m > profile.alt_for_variable_vert_speed_m
                    and profile.vert_speed_base_ms is not None
                    and profile.vert_speed_per_alt is not None
                ):
                    vs = profile.vert_speed_base_ms - profile.vert_speed_per_alt * (alt1_m + alt0_m) / 2.0
                else:
                    vs = profile.climb_vert_speed_ms
            else:
                vs = profile.descent_vert_speed_ms or -6.5
        else:
            vs = 7.5 if climb else -6.5
        if abs(vs) < 0.25:
            vs = 0.25 if climb else -0.25
        dt_sec = (alt1_m - alt0_m) / vs
        return abs(dt_sec) / 60.0

    def expected_speed_ms(self, alt_m: float, profile: Optional[PlatformProfile] = None) -> Optional[float]:
        """Estimate nominal TAS [m/s] for an aircraft at altitude [m] using platform.txt."""
        if not profile or profile.base_speed_ms is None:
            return None
        slope = profile.speed_per_alt or 0.0
        spd = profile.base_speed_ms + slope * max(0.0, alt_m)
        if profile.max_speed_ms is not None:
            spd = min(spd, profile.max_speed_ms)
        return float(spd)

    def rate_of_turn_deg_per_min(self, speed_ms: float, profile: Optional[PlatformProfile] = None) -> float:
        """Compute standard aircraft turn rate [deg/sec] matching moving_lines."""
        if profile and profile.rate_of_turn_dps:
            return float(profile.rate_of_turn_dps)
        bank_deg = profile.turn_bank_angle_deg if profile else 20.0
        g = 9.80665
        spd = max(speed_ms, 20.0)
        return math.degrees(g * math.tan(math.radians(bank_deg)) / spd)

    def load_platforms(self) -> List[PlatformProfile]:
        """Parse moving_lines ``platform.txt`` into PlatformProfile objects."""
        if self._platforms is not None:
            return self._platforms
        profiles: List[PlatformProfile] = []
        p_path = self.platform_txt
        if not p_path:
            self._platforms = profiles
            return profiles

        raw_lines = []
        for line in p_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            raw_lines.append(line)
        text = "\n".join(raw_lines)

        # Extract each top-level {...} dict block safely with ast.literal_eval
        blocks = re.findall(r"\{[^{}]*\}", text, flags=re.DOTALL)
        for blk in blocks:
            try:
                d = ast.literal_eval(blk)
            except (SyntaxError, ValueError):
                continue
            if not isinstance(d, dict) or "Platform" not in d:
                continue
            max_alt = d.get("max_alt")
            atc_flag = d.get("atc_altitude_rule")
            if atc_flag is None:
                atc_flag = bool(max_alt is not None and float(max_alt) > 7010.0)
            profiles.append(
                PlatformProfile(
                    platform=str(d["Platform"]),
                    names=[str(n) for n in d.get("names", [])],
                    max_alt_m=float(max_alt) if max_alt is not None else None,
                    base_speed_ms=float(d["base_speed"]) if d.get("base_speed") is not None else None,
                    speed_per_alt=float(d["speed_per_alt"]) if d.get("speed_per_alt") is not None else None,
                    max_speed_ms=float(d["max_speed"]) if d.get("max_speed") is not None else None,
                    max_speed_alt_m=float(d["max_speed_alt"]) if d.get("max_speed_alt") is not None else None,
                    descent_speed_decrease_ms=float(d.get("descent_speed_decrease") or 0.0),
                    climb_vert_speed_ms=float(d["climb_vert_speed"]) if d.get("climb_vert_speed") is not None else None,
                    descent_vert_speed_ms=float(d["descent_vert_speed"]) if d.get("descent_vert_speed") is not None else None,
                    alt_for_variable_vert_speed_m=(
                        float(d["alt_for_variable_vert_speed"])
                        if d.get("alt_for_variable_vert_speed") is not None
                        else None
                    ),
                    vert_speed_base_ms=float(d["vert_speed_base"]) if d.get("vert_speed_base") is not None else None,
                    vert_speed_per_alt=float(d["vert_speed_per_alt"]) if d.get("vert_speed_per_alt") is not None else None,
                    rate_of_turn_dps=float(d["rate_of_turn"]) if d.get("rate_of_turn") is not None else None,
                    turn_bank_angle_deg=float(d.get("turn_bank_angle") or 20.0),
                    atc_altitude_rule=bool(atc_flag),
                    preferred_file_format=[str(f) for f in d.get("preferred_file_format", [])],
                    pilot_format=str(d.get("pilot_format", "DD MM")),
                    raw=d,
                )
            )
        self._platforms = profiles
        return profiles

    def match_platform(self, name: Optional[str]) -> Optional[PlatformProfile]:
        """Match an aircraft/sheet name against ``platform.txt`` aliases."""
        if not name:
            return None
        needle = name.strip().lower()
        platforms = self.load_platforms()
        # Exact match first
        for p in platforms:
            if needle == p.platform.lower() or needle in [n.lower() for n in p.names]:
                return p
        # Substring match (e.g., "P3 Flight path" or "P-3B" -> "p3")
        for p in platforms:
            tokens = [p.platform.lower()] + [n.lower() for n in p.names]
            for t in sorted(tokens, key=len, reverse=True):
                if len(t) < 2:
                    continue
                if t[-1].isdigit():
                    pat = rf"(?<![a-z0-9]){re.escape(t)}(?![0-9])"
                else:
                    pat = rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])"
                if re.search(pat, needle):
                    return p
        return None

    def load_labels(self) -> Dict[str, Tuple[float, float]]:
        """Load named coordinates (airports, sites) from moving_lines ``labels.txt``."""
        out: Dict[str, Tuple[float, float]] = {}
        lp = self.labels_txt
        if not lp:
            return out
        for line in lp.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            parts = [p.strip() for p in re.split(r"[,\t]+", s)]
            if len(parts) < 3:
                continue
            try:
                lat = float(parts[1])
                lon = float(parts[2])
            except ValueError:
                continue
            label = parts[0].upper()
            out[label] = (lat, lon)
        return out
