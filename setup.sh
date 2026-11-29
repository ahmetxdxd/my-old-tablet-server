#!/bin/sh
# One-line install for Linux:
#   curl -fsSL https://raw.githubusercontent.com/ahmetxdxd/my-old-tablet-server/main/setup.sh | sh
# Downloads the latest release, checks its SHA-256 against the release's SHA256SUMS.txt, unpacks it to
# ~/.local/share/my-tablet-server/app, adds the `tablet` command and starts the setup wizard.
# Run it again to update; your settings (in ~/.config/my-tablet-server) are kept.
# MTS_VERSION=4.0.0 picks a version; MTS_FROM=DIR installs from a folder holding the release files
# (the tar.gz and SHA256SUMS.txt) without going online; MTS_NO_WIZARD=1 skips the wizard.
set -eu

REPO="ahmetxdxd/my-old-tablet-server"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}/my-tablet-server"
APP="$DATA/app"

say() { printf '%s\n' "$*"; }
die() { printf 'setup: %s\n' "$*" >&2; exit 1; }

command -v python3 >/dev/null 2>&1 || die "Python 3.9 or newer is needed. Install python3 and run this again."
python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' || die "Python 3.9 or newer is needed (found $(python3 -V 2>&1))."
command -v tar >/dev/null 2>&1 || die "tar is needed."

if command -v curl >/dev/null 2>&1; then
    fetch() { curl -fsSL --retry 2 -o "$2" "$1"; }
elif command -v wget >/dev/null 2>&1; then
    fetch() { wget -q -O "$2" "$1"; }
else
    die "curl or wget is needed."
fi

if command -v sha256sum >/dev/null 2>&1; then
    sha() { sha256sum "$1" | cut -d' ' -f1; }
elif command -v shasum >/dev/null 2>&1; then
    sha() { shasum -a 256 "$1" | cut -d' ' -f1; }
else
    sha() { python3 -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$1"; }
fi

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT INT TERM

VERSION="${MTS_VERSION:-}"
if [ -z "$VERSION" ] && [ -n "${MTS_FROM:-}" ]; then
    VERSION="$(ls "$MTS_FROM" | sed -n 's/^my-tablet-server-\([0-9.]*\)-linux\.tar\.gz$/\1/p' | sort -V | tail -n 1)"
    [ -n "$VERSION" ] || die "No my-tablet-server-<version>-linux.tar.gz in $MTS_FROM."
fi
if [ -z "$VERSION" ]; then
    fetch "https://api.github.com/repos/$REPO/releases/latest" "$TMP/latest.json" \
        || die "Could not ask GitHub for the latest release. Check the internet connection."
    VERSION="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["tag_name"].lstrip("v"))' "$TMP/latest.json")" \
        || die "GitHub's answer had no release in it."
fi
case "$VERSION" in
    *[!0-9.]*|"") die "Unexpected version: $VERSION" ;;
esac

NAME="my-tablet-server-$VERSION-linux"
BASE="https://github.com/$REPO/releases/download/v$VERSION"
if [ -n "${MTS_FROM:-}" ]; then
    say "Installing My Old Tablet Server $VERSION from $MTS_FROM ..."
    cp "$MTS_FROM/$NAME.tar.gz" "$MTS_FROM/SHA256SUMS.txt" "$TMP/" || die "$MTS_FROM must hold $NAME.tar.gz and SHA256SUMS.txt."
else
    say "Downloading My Old Tablet Server $VERSION ..."
    fetch "$BASE/$NAME.tar.gz" "$TMP/$NAME.tar.gz" || die "Download failed: $BASE/$NAME.tar.gz"
    fetch "$BASE/SHA256SUMS.txt" "$TMP/SHA256SUMS.txt" || die "Download failed: $BASE/SHA256SUMS.txt"
fi

WANT="$(awk -v f="$NAME.tar.gz" '$2 == f || $2 == "*" f { print $1 }' "$TMP/SHA256SUMS.txt")"
[ -n "$WANT" ] || die "SHA256SUMS.txt does not list $NAME.tar.gz."
GOT="$(sha "$TMP/$NAME.tar.gz")"
[ "$WANT" = "$GOT" ] || die "Checksum mismatch for $NAME.tar.gz (expected $WANT, got $GOT). Nothing was changed."
say "Checksum OK."

mkdir -p "$TMP/unpack"
tar -xzf "$TMP/$NAME.tar.gz" -C "$TMP/unpack"
[ -f "$TMP/unpack/$NAME/pc-core/tablet.py" ] || die "The download does not look like a release."

mkdir -p "$DATA"
if [ -d "$APP" ]; then
    rm -rf "$APP.old"
    mv "$APP" "$APP.old"
fi
mv "$TMP/unpack/$NAME" "$APP"
rm -rf "$APP.old"
chmod +x "$APP/linux/tablet" "$APP/linux/install.sh"

sh "$APP/linux/install.sh"

# A running PC service keeps using the old files until it restarts.
if python3 "$APP/pc-core/tablet.py" service status 2>/dev/null | grep -q "^PC agent: running"; then
    python3 "$APP/pc-core/tablet.py" service install >/dev/null 2>&1 || true
fi

case ":$PATH:" in
    *":$HOME/.local/bin:"*) ;;
    *) say "Note: add ~/.local/bin to PATH so the \`tablet\` command is found (or use $APP/linux/tablet)." ;;
esac

if [ -z "${MTS_NO_WIZARD:-}" ] && [ -r /dev/tty ]; then
    say ""
    # stdin is this script when it comes through a pipe, so the wizard reads the terminal instead.
    python3 "$APP/pc-core/tablet.py" setup </dev/tty || true
else
    say "Next: tablet setup"
fi
