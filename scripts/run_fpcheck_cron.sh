#!/usr/bin/env bash
# Cron wrapper for Flight Plan Checker (Miniforge/Anaconda + rclone)
#
# Example crontab entry (every 15 minutes):
#   */15 * * * * /path/to/Flight_plan_checker/scripts/run_fpcheck_cron.sh >> /var/log/fpcheck_cron.log 2>&1

set -euo pipefail

# --- Customize these paths for your server ---
CONDA_BASE="${CONDA_BASE:-$HOME/miniforge3}"
CONDA_ENV="${CONDA_ENV:-fpcheck}"
CONFIG_FILE="${CONFIG_FILE:-$HOME/Flight_plan_checker/scripts/cron_config.json}"
FP_REPO_DIR="${FP_REPO_DIR:-$HOME/fp}"

# Export SMTP password (or set it in ~/.fpcheck_env with chmod 600)
if [[ -f "$HOME/.fpcheck_env" ]]; then
  # shellcheck disable=SC1091
  source "$HOME/.fpcheck_env"
fi

# Activate miniforge/anaconda environment
if [[ -f "$CONDA_BASE/etc/profile.d/conda.sh" ]]; then
  # shellcheck disable=SC1091
  source "$CONDA_BASE/etc/profile.d/conda.sh"
  conda activate "$CONDA_ENV"
fi

# Optionally keep moving_lines reference data up to date
if [[ -d "$FP_REPO_DIR/.git" ]]; then
  git -C "$FP_REPO_DIR" pull --ff-only -q || true
fi
export MOVINGLINES_DIR="$FP_REPO_DIR/movinglines"

LOCK_FILE="${LOCK_FILE:-/tmp/fpcheck_cron.lock}"
echo "[$(date -u '+%Y-%m-%dT%H:%M:%SZ')] Starting fpcheck cron-sync..."
if command -v flock >/dev/null 2>&1; then
  flock -n "$LOCK_FILE" fpcheck cron-sync --config "$CONFIG_FILE" || echo "[$(date -u '+%Y-%m-%dT%H:%M:%SZ')] Skipping run (previous run still active or exited non-zero)."
else
  fpcheck cron-sync --config "$CONFIG_FILE"
fi
echo "[$(date -u '+%Y-%m-%dT%H:%M:%SZ')] Done."
