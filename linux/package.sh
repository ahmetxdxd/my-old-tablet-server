#!/bin/bash
# Builds the Linux release: dist/my-tablet-server-<version>-linux.tar.gz
# It holds the PC app, the tablet app and everything the installer pushes to the tablet. Third-party
# apps are never packed: the store downloads them.
set -euo pipefail
cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.."
VERSION="$(tr -d '[:space:]' < VERSION)"
NAME="my-tablet-server-$VERSION-linux"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
DEST="$STAGE/$NAME"

mkdir -p "$DEST/android/store" "$DEST/extras" dist
cp VERSION LICENSE README.md THIRD_PARTY.md start.sh "$DEST/"
cp -r linux "$DEST/linux"
rm -f "$DEST/linux/package.sh"
cp -r pc-core "$DEST/pc-core"
rm -rf "$DEST/pc-core/tests"
cp android/MyTabletServer.apk "$DEST/android/"
cp -r android/server "$DEST/android/server"
rm -rf "$DEST/android/server/tests"
cp -r android/store/catalog.json android/store/runtime android/store/hermes "$DEST/android/store/"
cp -r extras/screensavers "$DEST/extras/screensavers"
find "$DEST" -name __pycache__ -prune -exec rm -rf {} +

tar -C "$STAGE" -czf "dist/$NAME.tar.gz" "$NAME"
ls -la "dist/$NAME.tar.gz"
