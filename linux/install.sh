#!/bin/sh
# Adds My Tablet Server to this Linux PC: the `tablet` command (~/.local/bin) and an app-menu entry.
# Then connect the tablet over USB and run: tablet install
set -e
HERE="$(dirname "$(readlink -f "$0")")"
command -v python3 >/dev/null 2>&1 || { echo "Python 3.9 or newer is needed: install python3 first."; exit 1; }
command -v adb >/dev/null 2>&1 || echo "Note: adb is not installed yet (package android-tools or adb). The tablet needs it."
"$HERE/tablet" shortcut
echo
echo "Done. Connect the tablet over USB (USB debugging on) and run:  tablet install"
