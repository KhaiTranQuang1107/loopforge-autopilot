#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
PORT="${AUTOPILOT_PORT:-8095}"
LF_URL="${LOOPFORGE_URL:-http://127.0.0.1:8090}"
echo "Starting LoopForge Autopilot on http://localhost:${PORT} (LoopForge: ${LF_URL}) ..."
exec python3 server.py --host 0.0.0.0 --port "${PORT}" --loopforge-url "${LF_URL}"
