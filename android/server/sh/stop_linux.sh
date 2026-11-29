#!/system/bin/sh
# ==============================================================================
# My Tablet Server - Stop everything running inside the Linux chroot (mounts stay)
# ==============================================================================
# Run as root by the tablet server. Only processes whose root directory is the chroot are
# touched: sshd, crond, tmux and anything started from them. Android and the server are not.
# ==============================================================================

export PATH=/sbin:/vendor/bin:/system/sbin:/system/bin:/system/xbin
R=/data/local/linux
L=$R/lib/ld-musl-armhf.so.1
B=$R/bin/busybox

if [ ! -x "$L" ]; then
    echo "LINUX_STOP_OK"
    exit 0
fi
for dir in /proc/[0-9]*; do
    if [ "$("$L" "$B" readlink "$dir/root" 2>/dev/null)" = "$R" ]; then
        kill "${dir##*/}" 2>/dev/null
    fi
done
sleep 1
for dir in /proc/[0-9]*; do
    if [ "$("$L" "$B" readlink "$dir/root" 2>/dev/null)" = "$R" ]; then
        kill -9 "${dir##*/}" 2>/dev/null
    fi
done
echo "LINUX_STOP_OK"
