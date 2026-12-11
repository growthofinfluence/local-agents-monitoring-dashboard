#!/bin/bash
# Opens the GOI Agents monitor window; starts the local server first if it is not answering.
URL="http://127.0.0.1:8787/"
if ! curl -s -m 2 -o /dev/null "$URL"; then
  launchctl kickstart -k "gui/$(id -u)/com.goi.agents-monitor" 2>/dev/null || \
    nohup /usr/bin/python3 -I "$(dirname "$0")/server.py" >/dev/null 2>&1 &
  for i in 1 2 3 4 5 6 7 8 9 10; do curl -s -m 1 -o /dev/null "$URL" && break; sleep 0.5; done
fi
open -na "Google Chrome" --args --app="$URL" --window-size=1440,920
