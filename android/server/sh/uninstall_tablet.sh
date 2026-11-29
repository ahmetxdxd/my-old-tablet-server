#!/system/bin/sh
# ==============================================================================
# My Tablet Server - Revert a Rooted Tablet
# ==============================================================================
# Run as root by the tablet server (linux.py), which has already re-enabled the debloated apps.
# The boot hooks go first: if something stays mounted, a reboot then clears it for good.
# The last line is TABLET_UNINSTALL_OK, which the server checks for.
# ==============================================================================

export PATH=/sbin:/vendor/bin:/system/sbin:/system/bin:/system/xbin
R=/data/local/linux
WORK="${STAGE:-/data/local/tmp/tablet-uninstall}"
mkdir -p "$WORK"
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

echo "--> Removing the boot hooks..."
mount -o remount,rw /system 2>/dev/null
rm -f /system/su.d/90tablet-server 2>/dev/null
rmdir /system/su.d 2>/dev/null
if [ -f /system/etc/install-recovery.sh.bak ]; then
    mv /system/etc/install-recovery.sh.bak /system/etc/install-recovery.sh 2>/dev/null
fi
# Android has no sed: filter line by line, and write back in place because /system may be full.
# Also drops the older multi-line hook, whose if/fi lines must go together.
for hook in /system/etc/install-recovery.sh /system/bin/ddexe; do
    [ -f "$hook" ] || continue
    grep -q "My Tablet Server Auto-Boot Hook" "$hook" || continue
    skip=0
    while IFS= read -r line; do
        case "$line" in
            "# My Tablet Server Auto-Boot Hook") skip=3; continue ;;
            *"My Tablet Server Auto-Boot Hook"*) continue ;;
        esac
        if [ $skip -gt 0 ]; then skip=$((skip-1)); continue; fi
        echo "$line"
    done < "$hook" > "$WORK/hook.new" && cat "$WORK/hook.new" > "$hook"
    rm -f "$WORK/hook.new"
done
mount -o remount,ro /system 2>/dev/null

echo "--> Stopping Linux services..."
# (a version 2 install may have left its own audio bridge running)
bb pkill -9 -f AudioBridgeServer 2>/dev/null
if [ -x "$L" ]; then
    # Anything rooted in the chroot keeps its mounts busy
    for dir in /proc/[0-9]*; do
        if [ "$(bb readlink "$dir/root" 2>/dev/null)" = "$R" ]; then
            kill -9 "${dir##*/}" 2>/dev/null
        fi
    done
fi

echo "--> Unmounting virtual filesystems..."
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
    echo "[ERROR] $R is still mounted. Nothing was deleted. Reboot the tablet and run the uninstaller again."
    exit 1
fi

echo "--> Removing Linux and temporary files..."
# The audio bridge files belong to a version 2 install
rm -rf "$R" /data/local/alpine /data/local/audio_bridge.jar /data/local/start_audio_bridge.sh
rm -rf /data/local/tmp/audio_bridge.log /data/local/tmp/.ddexe.new
rm -rf "$WORK"

echo "TABLET_UNINSTALL_OK"
