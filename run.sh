#!/bin/bash
# Wrapper for launchd (launchd's own Python can hang on Desktop access, bash does not).
exec /usr/bin/python3 -I "$(cd "$(dirname "$0")" && pwd)/server.py"
