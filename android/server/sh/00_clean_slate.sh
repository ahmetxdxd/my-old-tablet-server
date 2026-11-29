#!/system/bin/sh
# ==============================================================================
# My Tablet Server - Clean Slate Before a Fresh Rooted Install
# ==============================================================================
# Run as root by the tablet server (linux.py) before a fresh install. The last line is
# CLEAN_SLATE_OK, which the server checks for.
# ==============================================================================

export PATH=/sbin:/vendor/bin:/system/sbin:/system/bin:/system/xbin
R=/data/local/linux
L=$R/lib/ld-musl-armhf.so.1
B=$R/bin/busybox

# Stock Android 4.4 has neither pkill nor umount -l: Alpine's busybox does
bb() {
    if [ -x "$L" ] && [ -f "$B" ]; then
        "$L" "$B" "$@"
    else
        "$@"
    fi
}

# An audio bridge left by a version 2 install would hold the ports the app needs now
bb pkill -9 -f AudioBridgeServer 2>/dev/null
if [ -x "$L" ]; then
    # Anything rooted in the chroot keeps its mounts busy
    for dir in /proc/[0-9]*; do
        if [ "$(bb readlink "$dir/root" 2>/dev/null)" = "$R" ]; then
            kill -9 "${dir##*/}" 2>/dev/null
        fi
    done
fi

for attempt in 1 2 3; do
    grep -q " $R" /proc/mounts || break
    # Deepest first, so /dev/pts leaves before /dev
    for mp in $(grep " $R" /proc/mounts | bb awk '{print $2}' | bb sort -r); do
        bb umount -l "$mp" 2>/dev/null || umount "$mp" 2>/dev/null
    done
    sleep 1
done

# A surviving bind mount would make rm -rf walk into Android's real /data: stop instead.
if grep -q " $R" /proc/mounts; then
    echo "[ERROR] $R is still mounted. Nothing was deleted. Reboot the tablet and run the installer again."
    exit 1
fi

rm -rf "$R" /data/local/alpine
mkdir -p "$R"
chmod 755 "$R"

echo "CLEAN_SLATE_OK"
