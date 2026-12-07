#!/bin/sh
# Claude Company - run ./start-linux.sh (Ctrl+C to stop)
cd "$(dirname "$0")"
(sleep 2; xdg-open http://localhost:8787 >/dev/null 2>&1) &
exec python3 claude_monitor.py
