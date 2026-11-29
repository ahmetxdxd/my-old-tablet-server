#!/system/bin/sh
# ==============================================================================
# My Tablet Server - Apply the current SSH policy to an existing install
# ==============================================================================
# Inputs staged by the server in $STAGE/config: sshd_config, root_password, add_key.
# The new config is validated by sshd before it replaces the old one, so a bad file can
# never lock anyone out; open sessions survive the reload.
# ==============================================================================

R=/data/local/linux
L=$R/lib/ld-musl-armhf.so.1
B=$R/bin/busybox
CFG="${STAGE:?STAGE is not set}/config"
in_chroot() {
    $L $B chroot $R /bin/sh -c "export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin; $1"
}

# Add the PC key before anything can turn password logins off
if [ -s "$CFG/add_key" ]; then
    mkdir -p "$R/root/.ssh"
    touch "$R/root/.ssh/authorized_keys"
    read -r KEY_LINE < "$CFG/add_key"
    grep -qF "$KEY_LINE" "$R/root/.ssh/authorized_keys" || echo "$KEY_LINE" >> "$R/root/.ssh/authorized_keys"
    chmod 700 "$R/root/.ssh"
    chmod 600 "$R/root/.ssh/authorized_keys"
fi

cp "$CFG/sshd_config" "$R/tmp/sshd_config.new"
if in_chroot "sshd -t -f /tmp/sshd_config.new" 2>/dev/null; then
    cat "$R/tmp/sshd_config.new" > "$R/etc/ssh/sshd_config"
    in_chroot "pkill -HUP -x sshd" 2>/dev/null
    echo "[SSH] Policy applied."
else
    echo "[SSH] WARNING: the new sshd_config failed validation; the old one stays in place."
fi
rm -f "$R/tmp/sshd_config.new"

if [ -s "$CFG/root_password" ]; then
    cp "$CFG/root_password" "$R/tmp/.rootpw"
    chmod 600 "$R/tmp/.rootpw"
    in_chroot 'echo "root:$(cat /tmp/.rootpw)" | chpasswd' >/dev/null 2>&1 && echo "[SSH] Root password replaced with the random one kept on the tablet."
    rm -f "$R/tmp/.rootpw"
fi
