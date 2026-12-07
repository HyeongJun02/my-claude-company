#!/bin/sh
# Claude Company - double-click to start (close this window to stop)
cd "$(dirname "$0")"
(sleep 2; open http://localhost:8787) &
exec python3 claude_monitor.py
