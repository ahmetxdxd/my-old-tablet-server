#!/bin/bash
# Compiles the Android-free helper classes with the desktop JDK and runs their tests.
set -e
cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
SRC=../src/com/mytabletserver/panel
OUT="$(mktemp -d)"
trap 'rm -rf "$OUT"' EXIT
javac --release 8 -Xlint:-options -d "$OUT" \
    "$SRC"/{BridgeRequest,BridgeArgs,LineReader,Chime,RetryBackoff,PcmGate,CctvQuota,PanelKeys}.java \
    com/mytabletserver/panel/HelperTests.java
java -cp "$OUT" com.mytabletserver.panel.HelperTests
