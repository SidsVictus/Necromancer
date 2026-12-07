#!/usr/bin/env sh
# Run the daily job (score, pick today and the days ahead, export the site) and keep a log.
# Safe to call from cron or any scheduler; this script does not register one.
# Logs go to data/logs (or $NECRO_LOG_DIR). Pass extra options through, e.g.:  scripts/daily.sh --out /tmp/site
set -u
cd "$(dirname "$0")/.." || exit 1
logdir="${NECRO_LOG_DIR:-data/logs}"
mkdir -p "$logdir"
log="$logdir/daily-$(date -u +%Y-%m-%d).log"
PYTHON="${PYTHON:-python}"
{
  echo "=== $(date -u '+%Y-%m-%d %H:%M:%S') UTC: necromancer daily $*"
  "$PYTHON" -m necromancer.cli daily "$@"
  code=$?
  echo "=== exit $code"
} >>"$log" 2>&1
tail -n 20 "$log"
exit "${code:-1}"
