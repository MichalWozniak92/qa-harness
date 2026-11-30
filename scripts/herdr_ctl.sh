#!/bin/sh
# All herdr calls of the harness go through qa.py herdr (scripts/herdr_ctl.py); this wrapper is for a terminal.
# Example: scripts/herdr_ctl.sh wait-any runs/task-ABC-1/<run_id> --timeout-ms 600000
set -eu
cd "$(dirname -- "$0")/.."
exec python3 qa.py herdr "$@"
