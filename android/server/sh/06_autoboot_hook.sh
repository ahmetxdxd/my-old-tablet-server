#!/system/bin/sh
# ==============================================================================
# My Tablet Server - Persistent Auto-Boot Hook Installation
# ==============================================================================
# Boot entry points (either one is enough, boot.sh tolerates being started twice):
#   * /system/su.d/90tablet-server  run by the SuperSU daemon. Needed because some firmwares
#     never run install-recovery.sh: on the SM-T210 the flash_recovery service is commented
#     out in init.rc and SuperSU starts through /system/bin/ddexe instead.
#   * /system/bin/ddexe  fallback when /system has no free block left for su.d (stock SM-T210).
#   * /system/etc/install-recovery.sh  for firmwares where init does run it.
# boot.sh then:
# 1. Enforces permissive SELinux rules.
# 2. Acquires CPU wake lock and starts thermal mitigation.
# 3. Mounts chroot virtual filesystems.
# 4. Starts OpenSSH and Crond inside the chroot. (The panel server and the audio bridge are
#    the Tablet Panel app's job now.)
# 5. Launches fullscreen terminal and attaches to shared tmux console.
# ==============================================================================

TARGET="/data/local/linux"
# Where the server keeps its root scripts: the thermal fix is boot.sh's companion
SCRIPTS="${SCRIPTS:-$(dirname "$0")}"

echo "[AutoBoot] 1/3 - Writing Boot Controller (/data/local/linux/boot.sh)..."
cp "$SCRIPTS/01_thermal_fix.sh" "$TARGET/thermal_fix.sh" 2>/dev/null
chmod 755 "$TARGET/thermal_fix.sh" 2>/dev/null

cat > "$TARGET/boot.sh" << 'BOOT_EOF'
#!/system/bin/sh
export PATH=/sbin:/vendor/bin:/system/sbin:/system/bin:/system/xbin
R=/data/local/linux
L=$R/lib/ld-musl-armhf.so.1
B=$R/bin/busybox

# Two entry points may fire at the same moment: only one instance does the work.
mkdir /dev/.tablet-boot-lock 2>/dev/null || exit 0
trap 'rmdir /dev/.tablet-boot-lock 2>/dev/null' EXIT

# Mount only what is missing, so running this again never stacks mounts.
is_mounted() { grep -q " $1 " /proc/mounts; }

# 1. SELinux policy adjustments
setenforce 0 2>/dev/null
/system/xbin/supolicy --live \
    "allow init system_data_file dir *" \
    "allow init system_data_file file *" \
    "allow init system_data_file lnk_file *" \
    "allow init system_data_file sock_file *" \
    "allow init system_data_file fifo_file *" \
    "allow init shell_data_file file *" >/dev/null 2>&1

# 2. Prevent deep CPU sleep
echo "tablet_server_lock" > /sys/power/wake_lock 2>/dev/null

# 3. Apply thermal throttling & rogue diagnostics freeze
if [ -f "$R/thermal_fix.sh" ]; then
    sh "$R/thermal_fix.sh" >/dev/null 2>&1 &
fi

# 4. Remount /data with suid,dev,rw
mount -o remount,rw,suid,dev /data 2>/dev/null

# 5. Mount chroot filesystems
mkdir -p $R/proc $R/sys $R/dev $R/dev/pts $R/system $R/data $R/android_data $R/sdcard $R/tmp $R/run $R/var/empty
chmod 755 $R/run $R/var/empty 2>/dev/null || true
chmod 1777 $R/tmp 2>/dev/null || true

is_mounted $R/proc || mount -t proc proc $R/proc 2>/dev/null
is_mounted $R/sys || mount -o bind /sys $R/sys 2>/dev/null || mount -t sysfs sysfs $R/sys 2>/dev/null
is_mounted $R/dev || mount -o bind /dev $R/dev 2>/dev/null
is_mounted $R/dev/pts || mount -o bind /dev/pts $R/dev/pts 2>/dev/null || mount -t devpts devpts $R/dev/pts 2>/dev/null
chmod 666 $R/dev/ptmx 2>/dev/null || true
is_mounted $R/system || mount -o bind /system $R/system 2>/dev/null
is_mounted $R/data || mount -o bind /data $R/data 2>/dev/null
is_mounted $R/android_data || mount -o bind /data/data $R/android_data 2>/dev/null || $L $B mount --bind /data/data $R/android_data 2>/dev/null
is_mounted $R/sdcard || mount -o bind /data/media/0 $R/sdcard 2>/dev/null || $L $B mount --bind /data/media/0 $R/sdcard 2>/dev/null

# 6. Start SSH and Cron Daemons inside Chroot
$L $B chroot $R /bin/sh -c "
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
mkdir -p /var/run /var/empty /dev/net
[ -e /dev/net/tun ] || ln -s /dev/tun /dev/net/tun 2>/dev/null
pgrep -x sshd >/dev/null || /usr/sbin/sshd
pgrep -x crond >/dev/null || /usr/sbin/crond
"

# 7. Wi-Fi & Terminal Display Initialization (once per boot, after Android has finished starting)
if mkdir /dev/.tablet-boot-ui 2>/dev/null; then
    (
        i=0
        while [ "$(getprop sys.boot_completed)" != "1" ] && [ $i -lt 60 ]; do
            sleep 5
            i=$((i + 1))
        done
        sleep 15
        settings put global wifi_sleep_policy 2 2>/dev/null
        settings put system screen_brightness_mode 0 2>/dev/null
        settings put system screen_off_timeout 600000 2>/dev/null
        svc power stayon true 2>/dev/null
        svc wifi enable 2>/dev/null

        for f in /sys/class/backlight/*/brightness; do echo 180 > "$f" 2>/dev/null; done
        am start -n jackpal.androidterm/.Term 2>/dev/null || true
    ) >/dev/null 2>&1 &
fi

BOOT_EOF

chmod 755 "$TARGET/boot.sh"

echo "[AutoBoot] 2/3 - Hooking into /system/su.d and /system/etc/install-recovery.sh..."

mount -o remount,rw /system 2>/dev/null

HOOK_FILE="/system/etc/install-recovery.sh"
if [ ! -f "$HOOK_FILE" ]; then
    echo "#!/system/bin/sh" > "$HOOK_FILE"
fi

# /data may not be mounted yet when these fire, so each hook waits for boot.sh to appear.
HOOK_LINE='(i=0; while [ ! -f /data/local/linux/boot.sh ] && [ $i -lt 60 ]; do sleep 2; i=$((i+1)); done; /system/bin/sh /data/local/linux/boot.sh) >/dev/null 2>&1 & # My Tablet Server Auto-Boot Hook'

if ! grep -q "/data/local/linux/boot.sh" "$HOOK_FILE"; then
    echo "" >> "$HOOK_FILE"
    echo "$HOOK_LINE" >> "$HOOK_FILE"
fi
chmod 755 "$HOOK_FILE"

if mkdir -p /system/su.d 2>/dev/null; then
    chmod 755 /system/su.d
    { echo "#!/system/bin/sh"; echo "$HOOK_LINE"; } > /system/su.d/90tablet-server 2>/dev/null
    chmod 755 /system/su.d/90tablet-server 2>/dev/null
fi

if [ ! -s /system/su.d/90tablet-server ]; then
    # No room for su.d. Patch SuperSU's launcher script in place: the rewrite stays inside the
    # block the file already owns, so it works on a completely full partition.
    DD=/system/bin/ddexe
    read -r DD_FIRST < "$DD" 2>/dev/null
    case "$DD_FIRST" in
        '#!'*)
            if grep -q "daemonsu" "$DD" && ! grep -q "/data/local/linux/boot.sh" "$DD"; then
                DD_TMP=/data/local/tmp/.ddexe.new
                while IFS= read -r line; do
                    echo "$line"
                    case "$line" in *daemonsu*) echo "$HOOK_LINE" ;; esac
                done < "$DD" > "$DD_TMP" && cat "$DD_TMP" > "$DD"
                rm -f "$DD_TMP"
            fi
            ;;
    esac
fi

mount -o remount,ro /system 2>/dev/null

if [ -s /system/su.d/90tablet-server ] || grep -q "/data/local/linux/boot.sh" /system/bin/ddexe 2>/dev/null; then
    echo "[AutoBoot] Boot hook is installed."
else
    echo "[AutoBoot] WARNING: only install-recovery.sh is hooked; if this firmware does not run it, start Linux from the Tablet Panel (Linux > Start)"
fi

echo "[AutoBoot] 3/3 - Completed! All server daemons will launch automatically on boot."
