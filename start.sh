#!/bin/sh
# Double-click this file (or run ./start.sh) to open My Tablet Server on Linux. Nothing is installed.
# For an icon on the desktop and in the app menu, run linux/install.sh once.
HERE="$(dirname "$(readlink -f "$0")")"
if ! command -v python3 >/dev/null 2>&1; then
  MESSAGE="My Tablet Server needs Python 3.9 or newer. Install python3 and try again."
  notify-send "My Tablet Server" "$MESSAGE" 2>/dev/null || true
  echo "$MESSAGE" >&2
  exit 1
fi
exec "$HERE/linux/tablet" ui
