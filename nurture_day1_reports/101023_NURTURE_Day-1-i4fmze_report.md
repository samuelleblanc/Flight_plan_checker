# Flight Plan Check Report — N777

**Overall Status:** `FAIL`  
**Generated (UTC):** `2026-12-28T19:28:41Z`  
**Source File:** `/home/antigravity/upload/3dea3468-98fc-4901-9725-d7234533b96f/101023_NURTURE_Day-1-i4fmze.xlsx` (`excel`)  
**Platform:** `b777` | **Date:** `2026-10-23` | **Campaign:** `NURTURE2027`

## Summary

| Metric | Value |
|---|---|
| Waypoints / Legs | 14 / 13 |
| Distance | 5349.7 NM (9907.7 km) |
| Total Time | 696 min |
| Max Altitude | 40000 ft MSL |
| Errors | 16 |
| Warnings | 35 |
| Info | 12 |
| FIR Crossings | 15 |
| Intersected Airspaces | 5 |

## Data Sources

- **moving_lines:** `/home/antigravity/flightplan_checker/vendor_fp/movinglines`
- **firs:** `firs.kmz (385 FIRs)`
- **faacifp18:** `FAACIFP18 (48138 fix keys, 13321 airports)`
- **faacifp18_sua:** `1545 UR zones (R/W/P/A/M/U)`
- **canadian_class_f:** `198 zones`

## FIR Crossings

| Leg | Transition | Coordinates | Nearest WP | Dist (NM) | Named? | FAACIFP18? | Suggested Fix |
|---|---|---|---|---|---|---|---|
| 2 | `KZDC → KZNY` | `36.9415, -72.6667` | `ZIBUT` | 0.1 | Yes | Yes | `36.9415, -72.6667` |
| 3 | `KZNY → OUT` | `41.1167, -67.0000` | `DOVEY` | 0.0 | Yes | Yes | `41.1167, -67.0000` |
| 4 | `OUT → KZNY` | `41.1167, -67.0000` | `DOVEY` | 0.0 | Yes | Yes | `41.1167, -67.0000` |
| 4 | `KZNY → CZQM` | `41.9600, -66.6233` | `DOVEY` | 53.5 | **No** | N/A | `VITOL` (`41.7833, -67.0000`; 19.9 NM) |
| 4 | `CZQM → CZUL` | `48.0243, -63.9141` | `N2305` | 70.6 | **No** | N/A | `48.0243, -63.9141` |
| 5 | `CZUL → CZQM` | `48.3266, -62.6979` | `N2305` | 57.0 | **No** | N/A | `48.3266, -62.6979` |
| 6 | `CZQM → KZNY` | `43.8519, -58.8252` | `GRUPI` | 1.1 | Yes | N/A | `43.8519, -58.8252` |
| 7 | `KZNY → CZQX` | `45.0000, -48.5776` | `OMSAT` | 186.7 | **No** | N/A | `45.0000, -48.5776` |
| 8 | `CZQX → BGGL` | `58.5000, -44.1519` | `N2309` | 27.1 | **No** | N/A | `58.5000, -44.1519` |
| 9 | `BGGL → CZQX` | `58.5000, -44.5381` | `N2309` | 24.8 | **No** | N/A | `58.5000, -44.5381` |
| 11 | `CZQX → CZQM` | `45.2909, -56.3574` | `GRUPI` | 136.4 | **No** | N/A | `PEPRA` (`44.9372, -56.2317`; 21.9 NM) |
| 11 | `CZQM → KZNY` | `43.1510, -61.8134` | `GRUPI` | 136.6 | **No** | N/A | `GAYBL` (`42.8333, -62.0000`; 20.8 NM) |
| 11 | `KZNY → OUT` | `41.1167, -67.0000` | `DOVEY` | 0.0 | Yes | Yes | `41.1167, -67.0000` |
| 12 | `OUT → KZNY` | `41.1167, -67.0000` | `DOVEY` | 0.0 | Yes | Yes | `41.1167, -67.0000` |
| 12 | `KZNY → KZDC` | `36.9421, -72.6667` | `ZIBUT` | 0.1 | Yes | Yes | `36.9421, -72.6667` |

## Intersected Airspaces

| Name | Type | Altitude Band | Status | Source |
|---|---|---|---|---|
| **W-387B** | `W` | `FL240 – UNLTD` | `PUBLISHED` | `FAACIFP18` |
| **W-387A** | `W` | `GND – 23999 ft MSL` | `PUBLISHED` | `FAACIFP18` |
| **W-386** | `W` | `GND – UNLTD` | `PUBLISHED` | `FAACIFP18` |
| **W-105A** | `W` | `GND – FL500` | `PUBLISHED` | `FAACIFP18` |
| **W-506** | `W` | `GND – FL500` | `PUBLISHED` | `FAACIFP18` |

## Findings

| Severity | Check | Code | Message | Recommendation |
|---|---|---|---|---|
| **ERROR** | `airspace` | `AIRSPACE_W_INTERSECT` | Leg 1 (KLFIX → ZIBUT, 13–40000 ft) intersects Warning airspace 'W-387B' (FL240 – UNLTD) [source: FAACIFP18]. | Reroute around W-387B, adjust altitude outside FL240 – UNLTD, or obtain prior ATC/using-agency clearance. Controlling agency: FAA NEW YORK ARTCC. |
| **ERROR** | `airspace` | `AIRSPACE_W_INTERSECT` | Leg 1 (KLFIX → ZIBUT, 13–40000 ft) intersects Warning airspace 'W-387A' (GND – 23999 ft MSL) [source: FAACIFP18]. | Reroute around W-387A, adjust altitude outside GND – 23999 ft MSL, or obtain prior ATC/using-agency clearance. Controlling agency: FAA NEW YORK ARTCC. |
| **ERROR** | `airspace` | `AIRSPACE_W_INTERSECT` | Leg 1 (KLFIX → ZIBUT, 13–40000 ft) intersects Warning airspace 'W-386' (GND – UNLTD) [source: FAACIFP18]. | Reroute around W-386, adjust altitude outside GND – UNLTD, or obtain prior ATC/using-agency clearance. Controlling agency: FAA NEW YORK ARTCC. |
| **ERROR** | `airspace` | `AIRSPACE_W_INTERSECT` | Leg 2 (ZIBUT → N2303, 40000–40000 ft) intersects Warning airspace 'W-387B' (FL240 – UNLTD) [source: FAACIFP18]. | Reroute around W-387B, adjust altitude outside FL240 – UNLTD, or obtain prior ATC/using-agency clearance. Controlling agency: FAA NEW YORK ARTCC. |
| **ERROR** | `airspace` | `AIRSPACE_W_INTERSECT` | Leg 12 (DOVEY → ZIBUT, 40000–40000 ft) intersects Warning airspace 'W-387B' (FL240 – UNLTD) [source: FAACIFP18]. | Reroute around W-387B, adjust altitude outside FL240 – UNLTD, or obtain prior ATC/using-agency clearance. Controlling agency: FAA NEW YORK ARTCC. |
| **ERROR** | `airspace` | `AIRSPACE_W_INTERSECT` | Leg 12 (DOVEY → ZIBUT, 40000–40000 ft) intersects Warning airspace 'W-105A' (GND – FL500) [source: FAACIFP18]. | Reroute around W-105A, adjust altitude outside GND – FL500, or obtain prior ATC/using-agency clearance. Controlling agency: FAA BOSTON ARTCC. |
| **ERROR** | `airspace` | `AIRSPACE_W_INTERSECT` | Leg 12 (DOVEY → ZIBUT, 40000–40000 ft) intersects Warning airspace 'W-506' (GND – FL500) [source: FAACIFP18]. | Reroute around W-506, adjust altitude outside GND – FL500, or obtain prior ATC/using-agency clearance. Controlling agency: FAA NEW YORK ARTCC. |
| **ERROR** | `airspace` | `AIRSPACE_W_INTERSECT` | Leg 13 (ZIBUT → KLFIX, 13–40000 ft) intersects Warning airspace 'W-387B' (FL240 – UNLTD) [source: FAACIFP18]. | Reroute around W-387B, adjust altitude outside FL240 – UNLTD, or obtain prior ATC/using-agency clearance. Controlling agency: FAA NEW YORK ARTCC. |
| **ERROR** | `airspace` | `AIRSPACE_W_INTERSECT` | Leg 13 (ZIBUT → KLFIX, 13–40000 ft) intersects Warning airspace 'W-387A' (GND – 23999 ft MSL) [source: FAACIFP18]. | Reroute around W-387A, adjust altitude outside GND – 23999 ft MSL, or obtain prior ATC/using-agency clearance. Controlling agency: FAA NEW YORK ARTCC. |
| **ERROR** | `airspace` | `AIRSPACE_W_INTERSECT` | Leg 13 (ZIBUT → KLFIX, 13–40000 ft) intersects Warning airspace 'W-386' (GND – UNLTD) [source: FAACIFP18]. | Reroute around W-386, adjust altitude outside GND – UNLTD, or obtain prior ATC/using-agency clearance. Controlling agency: FAA NEW YORK ARTCC. |
| **ERROR** | `waypoints` | `WP_FORBIDDEN_INITIAL_LETTER` | Waypoint name 'N2303' starts with 'N' — custom waypoint names must not begin with cardinal directions (N, S, E, W) or H. | Rename 'N2303' so it does not start with N, S, E, W, or H (and keep unique per flight). |
| **ERROR** | `waypoints` | `WP_FORBIDDEN_INITIAL_LETTER` | Waypoint name 'N2305' starts with 'N' — custom waypoint names must not begin with cardinal directions (N, S, E, W) or H. | Rename 'N2305' so it does not start with N, S, E, W, or H (and keep unique per flight). |
| **ERROR** | `waypoints` | `WP_FORBIDDEN_INITIAL_LETTER` | Waypoint name 'N2307' starts with 'N' — custom waypoint names must not begin with cardinal directions (N, S, E, W) or H. | Rename 'N2307' so it does not start with N, S, E, W, or H (and keep unique per flight). |
| **ERROR** | `waypoints` | `WP_FORBIDDEN_INITIAL_LETTER` | Waypoint name 'N2308' starts with 'N' — custom waypoint names must not begin with cardinal directions (N, S, E, W) or H. | Rename 'N2308' so it does not start with N, S, E, W, or H (and keep unique per flight). |
| **ERROR** | `waypoints` | `WP_FORBIDDEN_INITIAL_LETTER` | Waypoint name 'N2309' starts with 'N' — custom waypoint names must not begin with cardinal directions (N, S, E, W) or H. | Rename 'N2309' so it does not start with N, S, E, W, or H (and keep unique per flight). |
| **ERROR** | `waypoints` | `WP_FORBIDDEN_INITIAL_LETTER` | Waypoint name 'N2310' starts with 'N' — custom waypoint names must not begin with cardinal directions (N, S, E, W) or H. | Rename 'N2310' so it does not start with N, S, E, W, or H (and keep unique per flight). |
| **WARNING** | `airport` | `CLIMB_BUFFER_MARGINAL` | Departure climb reaches 40000 ft at ZIBUT 15.1 min (UTC) after departure — slightly below the recommended 20–30 min buffer. | Confirm aircraft climb performance or allow 20–30 min to reach cruise. |
| **WARNING** | `airport` | `FLIGHT_DURATION_NEAR_MAX` | Total flight duration (11.60 hr, UTC) exceeds the 11.4 hr warning threshold (12.0 hr NURTURE max). | Verify crew duty day, winds, and reserve margins. |
| **WARNING** | `altitude` | `ALT_HEMISPHERIC_RULE` | Leg 2 (ZIBUT → N2303) flies eastbound (72°T) at 40000 ft, which does not match the odd-thousand-ft IFR rule (nearest compliant: 39000 ft). | Adjust cruise altitude to 39000 ft (FL390) or confirm ATC block/exemption. |
| **WARNING** | `altitude` | `ALT_HEMISPHERIC_RULE` | Leg 3 (N2303 → DOVEY) flies eastbound (17°T) at 40000 ft, which does not match the odd-thousand-ft IFR rule (nearest compliant: 39000 ft). | Adjust cruise altitude to 39000 ft (FL390) or confirm ATC block/exemption. |
| **WARNING** | `altitude` | `ALT_HEMISPHERIC_RULE` | Leg 4 (DOVEY → N2305) flies eastbound (16°T) at 40000 ft, which does not match the odd-thousand-ft IFR rule (nearest compliant: 39000 ft). | Adjust cruise altitude to 39000 ft (FL390) or confirm ATC block/exemption. |
| **WARNING** | `altitude` | `ALT_HEMISPHERIC_RULE` | Leg 5 (N2305 → GRUPI) flies eastbound (148°T) at 40000 ft, which does not match the odd-thousand-ft IFR rule (nearest compliant: 39000 ft). | Adjust cruise altitude to 39000 ft (FL390) or confirm ATC block/exemption. |
| **WARNING** | `altitude` | `ALT_HEMISPHERIC_RULE` | Leg 6 (GRUPI → N2307) flies eastbound (146°T) at 40000 ft, which does not match the odd-thousand-ft IFR rule (nearest compliant: 39000 ft). | Adjust cruise altitude to 39000 ft (FL390) or confirm ATC block/exemption. |
| **WARNING** | `altitude` | `NAT_ALT_BELOW_FL430` | Leg 7 (N2307 → N2308) cruises at 40000 ft in NAT operations (CZQX), below the recommended FL430 (43000 ft) to stay well above the tracks. | Request FL430 (43000 ft) or higher for NAT operations. |
| **WARNING** | `altitude` | `ALT_HEMISPHERIC_RULE` | Leg 7 (N2307 → N2308) flies eastbound (48°T) at 40000 ft, which does not match the odd-thousand-ft IFR rule (nearest compliant: 39000 ft). | Adjust cruise altitude to 39000 ft (FL390) or confirm ATC block/exemption. |
| **WARNING** | `altitude` | `NAT_ALT_BELOW_FL430` | Leg 8 (N2308 → N2309) cruises at 40000 ft in NAT operations (CZQX), below the recommended FL430 (43000 ft) to stay well above the tracks. | Request FL430 (43000 ft) or higher for NAT operations. |
| **WARNING** | `altitude` | `NAT_ALT_BELOW_FL430` | Leg 9 (N2309 → N2310) cruises at 40000 ft in NAT operations (CZQX), below the recommended FL430 (43000 ft) to stay well above the tracks. | Request FL430 (43000 ft) or higher for NAT operations. |
| **WARNING** | `altitude` | `NAT_ALT_BELOW_FL430` | Leg 10 (N2310 → OMSAT) cruises at 40000 ft in NAT operations (CZQX), below the recommended FL430 (43000 ft) to stay well above the tracks. | Request FL430 (43000 ft) or higher for NAT operations. |
| **WARNING** | `fir` | `FIR_MISSING_WAYPOINT` | Leg 4 crosses FIR boundary (KZNY → CZQM) without a waypoint (nearest is DOVEY at 53.4 NM). | Insert published FAACIFP18 fix VITOL (19.9 NM from FIR boundary). Paste into Excel -> Lat: 41.7833, Lon: -67.0000, WP: VITOL (N41 47.0, W067 00.0) |
| **WARNING** | `fir` | `FIR_MISSING_WAYPOINT` | Leg 4 crosses FIR boundary (CZQM → CZUL) without a waypoint (nearest is N2305 at 70.6 NM). | Insert a named waypoint within 5.0 NM of FIR boundary. Paste into Excel -> Lat: 48.0243, Lon: -63.9141, WP: <5-CHAR-FIX> (N48 01.5, W063 54.8) |
| **WARNING** | `fir` | `FIR_MISSING_WAYPOINT` | Leg 5 crosses FIR boundary (CZUL → CZQM) without a waypoint (nearest is N2305 at 57.0 NM). | Insert a named waypoint within 5.0 NM of FIR boundary. Paste into Excel -> Lat: 48.3266, Lon: -62.6979, WP: <5-CHAR-FIX> (N48 19.6, W062 41.9) |
| **WARNING** | `fir` | `FIR_MISSING_WAYPOINT` | Leg 7 crosses FIR boundary (KZNY → CZQX) without a waypoint (nearest is OMSAT at 186.7 NM). | Insert a named waypoint within 5.0 NM of FIR boundary. Paste into Excel -> Lat: 45.0000, Lon: -48.5776, WP: <5-CHAR-FIX> (N45 00.0, W048 34.7) |
| **WARNING** | `fir` | `FIR_MISSING_WAYPOINT` | Leg 8 crosses FIR boundary (CZQX → BGGL) without a waypoint (nearest is N2309 at 27.1 NM). | Insert a named waypoint within 5.0 NM of FIR boundary. Paste into Excel -> Lat: 58.5000, Lon: -44.1519, WP: <5-CHAR-FIX> (N58 30.0, W044 09.1) |
| **WARNING** | `fir` | `FIR_MISSING_WAYPOINT` | Leg 9 crosses FIR boundary (BGGL → CZQX) without a waypoint (nearest is N2309 at 24.8 NM). | Insert a named waypoint within 5.0 NM of FIR boundary. Paste into Excel -> Lat: 58.5000, Lon: -44.5381, WP: <5-CHAR-FIX> (N58 30.0, W044 32.3) |
| **WARNING** | `fir` | `FIR_MISSING_WAYPOINT` | Leg 11 crosses FIR boundary (CZQX → CZQM) without a waypoint (nearest is GRUPI at 136.4 NM). | Insert published FAACIFP18 fix PEPRA (21.9 NM from FIR boundary). Paste into Excel -> Lat: 44.9372, Lon: -56.2317, WP: PEPRA (N44 56.2, W056 13.9) |
| **WARNING** | `fir` | `FIR_MISSING_WAYPOINT` | Leg 11 crosses FIR boundary (CZQM → KZNY) without a waypoint (nearest is GRUPI at 136.6 NM). | Insert published FAACIFP18 fix GAYBL (20.8 NM from FIR boundary). Paste into Excel -> Lat: 42.8333, Lon: -62.0000, WP: GAYBL (N42 50.0, W062 00.0) |
| **WARNING** | `physics` | `SPEED_EXCEEDS_ENVELOPE` | Leg 1 (KLFIX → ZIBUT) implies 706 kts, exceeding platform limit (~552 kts). | Check leg timing, distance, or aircraft platform selection. |
| **WARNING** | `physics` | `LEG_TOO_LONG` | Leg 4 (DOVEY → N2305) is 506.2 NM, 70 min — exceeds ~1 hr / ~450 NM waypoint spacing guidance. | Add intermediate waypoints roughly every ~450 NM / 1 hr (aircraft flies great-circle routing between points; add closer points if a specific track is required). |
| **WARNING** | `physics` | `LEG_TOO_LONG` | Leg 7 (N2307 → N2308) is 973.8 NM, 128 min — exceeds ~1 hr / ~450 NM waypoint spacing guidance. | Add intermediate waypoints roughly every ~450 NM / 1 hr (aircraft flies great-circle routing between points; add closer points if a specific track is required). |
| **WARNING** | `physics` | `LEG_TOO_LONG` | Leg 8 (N2308 → N2309) is 563.1 NM, 77 min — exceeds ~1 hr / ~450 NM waypoint spacing guidance. | Add intermediate waypoints roughly every ~450 NM / 1 hr (aircraft flies great-circle routing between points; add closer points if a specific track is required). |
| **WARNING** | `physics` | `LEG_TOO_LONG` | Leg 9 (N2309 → N2310) is 561.3 NM, 67 min — exceeds ~1 hr / ~450 NM waypoint spacing guidance. | Add intermediate waypoints roughly every ~450 NM / 1 hr (aircraft flies great-circle routing between points; add closer points if a specific track is required). |
| **WARNING** | `physics` | `LEG_TOO_LONG` | Leg 11 (OMSAT → DOVEY) is 736.4 NM, 92 min — exceeds ~1 hr / ~450 NM waypoint spacing guidance. | Add intermediate waypoints roughly every ~450 NM / 1 hr (aircraft flies great-circle routing between points; add closer points if a specific track is required). |
| **WARNING** | `waypoints` | `WP_ALIAS_FOR_PUBLISHED_FIX` | Waypoint 'KLFIX' is 0.04 NM from published AIRPORT 'KLFI' — do not give named ATC waypoints an alternate name. | Use the published identifier 'KLFI' directly and annotate it on the routing sheet. |
| **WARNING** | `waypoints` | `WP_COORD_NOT_TENTH_MIN` | Waypoint N2303 (38.0028, -68.2771) is not rounded to 0.1 min (DDD MM.M) and will be rounded by pilot/FMS systems. | Round coordinates to nearest whole minute (DDD MM) or at least 0.1 min (DDD MM.M), or use radial/DME for satellite underflights. |
| **WARNING** | `waypoints` | `WP_COORD_NOT_TENTH_MIN` | Waypoint N2305 (49.1505, -63.4110) is not rounded to 0.1 min (DDD MM.M) and will be rounded by pilot/FMS systems. | Round coordinates to nearest whole minute (DDD MM) or at least 0.1 min (DDD MM.M), or use radial/DME for satellite underflights. |
| **WARNING** | `waypoints` | `WP_COORD_NOT_TENTH_MIN` | Waypoint N2307 (41.1638, -56.4367) is not rounded to 0.1 min (DDD MM.M) and will be rounded by pilot/FMS systems. | Round coordinates to nearest whole minute (DDD MM) or at least 0.1 min (DDD MM.M), or use radial/DME for satellite underflights. |
| **WARNING** | `waypoints` | `WP_COORD_NOT_TENTH_MIN` | Waypoint N2308 (50.5040, -37.3018) is not rounded to 0.1 min (DDD MM.M) and will be rounded by pilot/FMS systems. | Round coordinates to nearest whole minute (DDD MM) or at least 0.1 min (DDD MM.M), or use radial/DME for satellite underflights. |
| **WARNING** | `waypoints` | `WP_COORD_NOT_TENTH_MIN` | Waypoint N2309 (58.9115, -44.5044) is not rounded to 0.1 min (DDD MM.M) and will be rounded by pilot/FMS systems. | Round coordinates to nearest whole minute (DDD MM) or at least 0.1 min (DDD MM.M), or use radial/DME for satellite underflights. |
| **WARNING** | `waypoints` | `WP_COORD_NOT_TENTH_MIN` | Waypoint N2310 (49.5840, -45.2691) is not rounded to 0.1 min (DDD MM.M) and will be rounded by pilot/FMS systems. | Round coordinates to nearest whole minute (DDD MM) or at least 0.1 min (DDD MM.M), or use radial/DME for satellite underflights. |
| **WARNING** | `waypoints` | `WP_COORD_NOT_TENTH_MIN` | Waypoint KLFIX (37.0829, -76.3605) is not rounded to 0.1 min (DDD MM.M) and will be rounded by pilot/FMS systems. | Round coordinates to nearest whole minute (DDD MM) or at least 0.1 min (DDD MM.M), or use radial/DME for satellite underflights. |
| **WARNING** | `waypoints` | `WP_ALIAS_FOR_PUBLISHED_FIX` | Waypoint 'KLFIX' is 0.00 NM from published AIRPORT 'KLFI' — do not give named ATC waypoints an alternate name. | Use the published identifier 'KLFI' directly and annotate it on the routing sheet. |
| **INFO** | `dropsonde` | `DROPSONDE_NONE_FOUND` | No dropsonde points found in Special_points/Annotations (pass --dropsonde-file if external). | — |
| **INFO** | `fir` | `FIR_CROSSING_OK` | FIR boundary crossing (KZDC → KZNY) uses named waypoint 'ZIBUT' (0.1 NM from boundary) (verified in FAACIFP18). | — |
| **INFO** | `fir` | `FIR_CROSSING_OK` | FIR boundary crossing (KZNY → OUTSIDE) uses named waypoint 'DOVEY' (0.0 NM from boundary) (verified in FAACIFP18). | — |
| **INFO** | `fir` | `FIR_CROSSING_OK` | FIR boundary crossing (OUTSIDE → KZNY) uses named waypoint 'DOVEY' (0.0 NM from boundary) (verified in FAACIFP18). | — |
| **INFO** | `fir` | `FIR_CROSSING_OK` | FIR boundary crossing (CZQM → KZNY) uses named waypoint 'GRUPI' (1.1 NM from boundary). | — |
| **INFO** | `fir` | `FIR_CROSSING_OK` | FIR boundary crossing (KZNY → OUTSIDE) uses named waypoint 'DOVEY' (0.0 NM from boundary) (verified in FAACIFP18). | — |
| **INFO** | `fir` | `FIR_CROSSING_OK` | FIR boundary crossing (OUTSIDE → KZNY) uses named waypoint 'DOVEY' (0.0 NM from boundary) (verified in FAACIFP18). | — |
| **INFO** | `fir` | `FIR_CROSSING_OK` | FIR boundary crossing (KZNY → KZDC) uses named waypoint 'ZIBUT' (0.1 NM from boundary) (verified in FAACIFP18). | — |
| **INFO** | `waypoints` | `WP_COORD_NOT_WHOLE_MINUTE` | Waypoint KLFIX is not rounded to the nearest whole minute (DDD MM). | Consider rounding to nearest whole minute (DDD MM) for easier ATC coordination unless exact precision is required. |
| **INFO** | `waypoints` | `WP_COORD_NOT_WHOLE_MINUTE` | Waypoint GRUPI is not rounded to the nearest whole minute (DDD MM). | Consider rounding to nearest whole minute (DDD MM) for easier ATC coordination unless exact precision is required. |
| **INFO** | `waypoints` | `WP_REPEATED_NAME` | Waypoint name 'DOVEY' is repeated at the same location (WP #4 and WP #12). | Use unique names for distinct coordinates to avoid FMS/ForeFlight import errors. |
| **INFO** | `waypoints` | `WP_REPEATED_NAME` | Waypoint name 'ZIBUT' is repeated at the same location (WP #2 and WP #13). | Use unique names for distinct coordinates to avoid FMS/ForeFlight import errors. |
