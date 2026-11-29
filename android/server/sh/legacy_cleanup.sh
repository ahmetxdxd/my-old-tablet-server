#!/system/bin/sh
# ==============================================================================
# My Tablet Server - Retire what a version 2 install left running
# ==============================================================================
# Run once as root by the tablet server after an upgrade. Version 2 started a Python panel inside the
# chroot (it would fight the app's server for port 5057) and an audio bridge with app_process (it
# would hold ports 4711/4712, which the app owns now). Its boot.sh looks for the two starter
# scripts removed here, so a reboot does not bring them back.
# ==============================================================================

export PATH=/sbin:/vendor/bin:/system/sbin:/system/bin:/system/xbin
R=/data/local/linux
L=$R/lib/ld-musl-armhf.so.1
B=$R/bin/busybox

bb() {
    if [ -x "$L" ] && [ -f "$B" ]; then "$L" "$B" "$@"; else "$@"; fi
}

bb pkill -9 -f AudioBridgeServer 2>/dev/null
for dir in /proc/[0-9]*; do
    if bb grep -q "opt/tablet-panel/server.py" "$dir/cmdline" 2>/dev/null; then
        kill "${dir##*/}" 2>/dev/null
    fi
done
rm -f /data/local/start_audio_bridge.sh /data/local/audio_bridge.jar \
      "$R/start_audio_bridge.sh" "$R/audio_bridge.jar" "$R/opt/tablet-panel/start.sh" 2>/dev/null
echo "LEGACY_CLEANUP_OK"
