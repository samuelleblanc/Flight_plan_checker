# Research Flight Plan Checker (`flightplan-checker`)

[![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/samuelleblanc/Flight_plan_checker/blob/main/notebooks/Flight_Plan_Checker_Colab.ipynb)

Automated pilot, FAA, FIR, and airspace safety checker for **already prepared research flight plans** (Excel `.xlsx`/`.xlsm` or `.kml`/`.kmz`), built on top of [`samuelleblanc/fp` (`moving_lines`)](https://github.com/samuelleblanc/fp).

> **Google Colab Workflow:** Click **Open In Colab** above to run in your browser with zero local setup — upload any `.xlsx` / `.kml` / `.kmz` flight plan, view the interactive map and findings inline, and download the annotated Excel/KML/HTML reports.

## Highlights

- **Headless `moving_lines` wrapper** (`movinglines_bridge.py`): imports and wraps `map_utils.py`, `flightnav_utils.py`, and pure helper functions from `excel_interface.py` (including `atc_snap_alt`, `format_lat_lon`, `one_line_points`, and `platform.txt` profiles) **without requiring live Excel / `xlwings` or a GUI**.
- **Excel & KML/KMZ loaders**: reads native `moving_lines` multi-sheet workbooks (skipping `Special_points`) and `save2kml()` exports (including automatic 10× Google Earth altitude de-scaling), plus generic flight plan spreadsheets and KML tracks.
- **FIR boundary checks (`firs.kmz`)**: detects every entry, exit, and boundary crossing, verifies a **named waypoint** sits within tolerance (default 5 NM), checks whether it is a real published FAA fix/navaid in `FAACIFP18`, and suggests the nearest published fix when missing or unpublished.
- **Altitude-aware airspace checks**:
  - Offline **US Restricted (`R`), Warning (`W`), Prohibited (`P`), Alert (`A`), MOA (`M`), and Special (`U`)** airspace parsed directly from `moving_lines`'s bundled ARINC 424 `FAACIFP18` (with floor/ceiling and arcs/circles).
  - Bundled **`Canadian_classF_Airspaces.kmz`** (`CYR`, `CYD`, optional `CYA`) with `<SimpleData>` floor/ceiling parsing.
  - Optional **live FAA SUA WFS** (`sua.faa.gov`) fetcher mirroring `movinglines/gui.py` (active/scheduled/undefined status with graceful offline fallback).
  - **User-supplied local airspace files** (`.geojson`, `.kml`/`.kmz`, OpenAir `.air`).
- **Pilot & FAA navigation checks**:
  - **ATC hemispheric altitude rule** (odd/even thousand-ft east/westbound, wrapping `excel_interface.dict_position.atc_snap_alt` and `platform.txt`).
  - **Waypoint naming & integrity** (5-char FAA/FMS format, rDME/oceanic exceptions, duplicates, missing names, bounds).
  - **Flight physics & timing** (non-monotonic UTC, excessive climb/descent rate, speed envelope, short turn/climb legs).
  - **Airport elevation & climb/descent buffer** (start/stop at airport elevation via `FAACIFP18` or user override; warns/errors if cruise altitude is reached/departed without a ~20–30 min TOC/TOD waypoint buffer).
- **Multi-format outputs**: terminal summary, Markdown report, JSON report, self-contained interactive **Leaflet HTML map** (with altitude profile chart and filterable findings), annotated **Excel (`.xlsx`)** (`Check_Status`/`Check_Flags` + `Audit_Summary` + `FIR_Crossings`), and annotated **KML/KMZ** with flagged issue pins and suggested fixes.

## Installation

```bash
cd flightplan_checker
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

The bundled `vendor_fp/movinglines` checkout provides `moving_lines` helpers and reference data (`firs.kmz`, `Canadian_classF_Airspaces.kmz`, `FAACIFP18`, `platform.txt`, `labels.txt`). To use a different local checkout of `samuelleblanc/fp`, pass `--movinglines-dir /path/to/movinglines` or set the `MOVINGLINES_DIR` environment variable.

## Usage

```bash
# List available checks
fpcheck list-checks

# Run demo (generates sample moving_lines Excel + KML plans and all report formats)
fpcheck demo --work-dir ./demo_output

# Check an Excel or KML/KMZ flight plan offline and write all outputs
fpcheck check my_flight.xlsx --out-dir ./audit_reports

# Enable live FAA SUA WFS (active/scheduled status) + add local GeoJSON/OpenAir file
fpcheck check my_flight.kml --live-sua --airspace-file custom_tfr.geojson --html map.html

# Override platform, airport elevations, or FIR tolerance
fpcheck check my_flight.xlsx --platform dc8 --fir-tolerance-nm 3.0 --dep-alt-ft 2543 --arr-alt-ft 2543 --enforce-alt-rule

# Auto-generate a cleaned _proposed.xlsx plan (add -i / --interactive for guided Q&A)
fpcheck check my_flight.xlsx --out-dir ./audit_reports --propose --interactive
```

## Guided Q&A Fix Wizard (Colab & CLI)

After running checks, the interactive wizard inspects only the issues found in your flight plan and asks targeted questions before generating `<stem>_proposed.xlsx` (plus checked KML, Markdown report, and Leaflet map):

- **Google Colab / Jupyter** (`notebooks/Flight_Plan_Checker_Colab.ipynb`, Cell 4): calls `launch_notebook_wizard(...)` with `ipywidgets` controls for airport elevations, `N/S/E/W/H` numbered-waypoint renaming prefix, published ATC fix aliases, coordinate rounding (`DDD MM.M`, `DDD MM`, or keep exact specific waypoints), per-airspace lateral detour checkboxes, FIR crossing strategy (snap to published fix vs. insert `F01`/`F02`), long-leg splitting, TOC/TOD climb/descent buffers, Canadian FL290 / NAT FL430 / odd-even cruise altitudes, and early takeoff curfew shifting.
- **CLI**: pass `--propose --interactive` (or `-i`, which implies `--propose`) to answer the same questions in the terminal and print a Before → After error/warning summary.

## Automated Google Drive Cron Sync (`rclone` + `mutt`/`smtp`)

Copy `scripts/cron_config.example.json` to your local config and run via `scripts/run_fpcheck_cron.sh` (which wraps execution in `flock` to prevent overlapping cron runs):

```bash
fpcheck cron-sync --config /path/to/cron_config.json --dry-run
```

### Avoiding Google Drive `rclone` Rate Limits

1. **Use your own Google Cloud OAuth `client_id` / `client_secret`** in `rclone config` (rclone's shared default `client_id` is heavily rate-limited): create a Desktop OAuth client in Google Cloud Console with the Google Drive API enabled and update your `gdrive` remote via `rclone config`.
2. **Do not shell-escape spaces in JSON**: write `"rclone_remote": "gdrive:NURTURE/2027 Deployment/Flight Planning"` (no backslashes; `cron_sync.py` also normalizes `\ ` defensively).
3. **Built-in throttling & retry**: `cron_sync.py` passes `--tpslimit`, `--tpslimit-burst`, `--checkers`, `--transfers`, `--fast-list`, `--max-depth`, `--drive-pacer-min-sleep`, `--retries`, `--low-level-retries`, and `--exclude` directly to `rclone`, supports `recent_days` (`--max-age`), and retries transient `429`/`rateLimitExceeded` responses with exponential backoff.

### Emailing the File Creator & Last Modifier

When `"email_file_authors": true` is set, `cron_sync.py`:
- Queries Google Drive v3 API directly using the OAuth token from `rclone.conf` (`files.get?supportsAllDrives=true` and `revisions.list` as fallback for Shared Drives where `owners` is omitted) to obtain creator and last-modifier names/emails.
- Reads `.xlsx` document properties (`creator`, `lastModifiedBy`) via `openpyxl` as an additional fallback.
- Maps display names (exact or case-insensitive substring) to addresses via `"user_email_map"` in `cron_config.json`, merges and deduplicates them with `"email_to"`, and sends the report with `mutt` (default) or `smtp`.

## Recommended Future Checks (Easy to Add)

The check runner (`flightplan_checker/checks/__init__.py`) is modular so new checks can be added later:

1. **Terrain / Minimum Safe Altitude (MSA) clearance**: check legs against `movinglines/elevation_10KMmd_GMTEDmd.tif`.
2. **Fuel, range & endurance reserve**: verify total flight time/distance against platform fuel burn and IFR reserve (45 min).
3. **RVSM & Class A / oceanic entry requirements**: verify equipment/altitude transitions at FL180 and FL290–FL410, plus NAT/POCATS alignment using `movinglines/nat_decode.py`.
4. **Live TFR / NOTAM integration**: ingest temporary flight restrictions (e.g., FAA TFR GeoJSON feeds) into the local airspace layer.
5. **Magnetic vs. true course conversion**: apply WMM/IGRF declination (or `FAACIFP18` VOR magvar) to the ATC hemispheric altitude rule and `rDME` naming checks.
6. **Solar zenith / science-window validation**: verify leg SZA/sunlit requirements for optical/remote-sensing campaigns using `movinglines/map_utils.py`.
7. **Diversion / alternate airport reachability**: flag legs exceeding max distance from a suitable alternate airport.

## Testing

```bash
pytest
```
