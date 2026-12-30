#!/usr/bin/env bash
APP_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$APP_DIR"
exec python3 "$APP_DIR/main.py" --fb >> /tmp/zeroconsole.log 2>&1
