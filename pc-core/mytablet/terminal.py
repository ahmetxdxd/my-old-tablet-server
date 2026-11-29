"""`tablet terminal` and `tablet run`: the tablet's Linux console and commands.

Interactive console: ssh to the tablet's sshd (USB through `adb forward`, Wi-Fi direct), attaching the
shared tmux `console` session. Host-key policy (as before):
  * USB (a forwarded 127.0.0.1 port): many tablets share that address, so keys are not pinned;
    the traffic never leaves the cable.
  * Wi-Fi: keys are pinned on first use in a private known_hosts file. A changed key makes ssh
    refuse (possible MITM); after a legitimate reinstall run: tablet forget-host <ip>
Fallback without sshd: `adb shell su` + chroot (rooted, USB only).
"""

import base64
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys

from . import adb as adb_mod
from . import config, link

SSH_PORT = 22
LOCAL_SSH_PORT = 2222
ATTACH = ("console 2>/dev/null || tmux new-session -A -s console 2>/dev/null || exec /bin/bash -l 2>/dev/null "
          "|| exec /bin/sh -l")
PATH_EXPORT = "export PATH=/usr/local/bin:/usr/local/sbin:/usr/bin:/usr/sbin:/bin:/sbin:$PATH"
CHROOT_PREFIX = ("L=/data/local/linux/lib/ld-musl-armhf.so.1; B=/data/local/linux/bin/busybox; R=/data/local/linux; ")
CHROOT_ENTER = (CHROOT_PREFIX + "if [ -f $R/enter.sh ]; then sh $R/enter.sh; elif [ -f $R/bin/bash ]; "
                "then $L $B chroot $R /bin/bash; else $L $B chroot $R /bin/sh; fi")


def ssh_options(over_usb):
    if over_usb:
        return ["-o", "StrictHostKeyChecking=no", "-o", f"UserKnownHostsFile={os.devnull}", "-o", "LogLevel=ERROR"]
    return ["-o", "StrictHostKeyChecking=accept-new", "-o", f"UserKnownHostsFile={config.path('known_hosts')}"]


def chroot_command(argv):
    """adb shell command running argv inside the chroot; the command travels base64-encoded so no
    character can break out of the nested adb / su / chroot quoting."""
    inner = PATH_EXPORT + "; " + " ".join(shlex.quote(a) for a in argv)
    encoded = base64.b64encode(inner.encode()).decode()
    return (f"su -c '{CHROOT_PREFIX}SH=/bin/sh; [ -f $R/bin/bash ] && SH=/bin/bash; "
            f"D=$(echo {encoded} | $L $B base64 -d); $L $B chroot $R $SH -c \"$D\"'")


def tablet_ssh_port(lk):
    """22 for the rooted chroot; the proot Linux of a tablet without root listens higher (8022 by default)."""
    try:
        data = lk.action("linux", op="status").get("data") or {}
    except link.LinkError:
        return SSH_PORT
    port = data.get("port")
    return port if isinstance(port, int) and 0 < port < 65536 else SSH_PORT


def _ssh_endpoint(lk, adb):
    port = tablet_ssh_port(lk)
    if lk.kind == "usb":
        return "127.0.0.1", adb.ensure_forward(lk.serial, port, preferred_local=LOCAL_SSH_PORT), True
    return lk.ip, port, False


def _port_answers(host, port):
    try:
        socket.create_connection((host, port), timeout=3).close()
        return True
    except OSError:
        return False


def _ssh_works(host, port, options):
    argv = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=2", *options, "-p", str(port), f"root@{host}", "exit"]
    try:
        return subprocess.run(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                              timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def open_console(adb=None, target=None, manual_ip=None):
    adb = adb or adb_mod.Adb()
    lk = link.wifi_link(manual_ip, config.token()) if manual_ip else link.connect(target, adb)
    if shutil.which("ssh"):
        host, port, usb = _ssh_endpoint(lk, adb)
        options = ssh_options(usb)
        # The proot Linux may still use its password (shown on the tablet): let ssh ask for it
        if _ssh_works(host, port, options) or (port != SSH_PORT and _port_answers(host, port)):
            print(f"Connected to {lk.label}: live console (tmux 'console'). Detach with Ctrl-b d.")
            return subprocess.call(["ssh", *options, "-p", str(port), "-t", f"root@{host}", ATTACH])
    if lk.serial and adb.has_root(lk.serial):
        print("SSH is not available on the tablet: using the adb root shell instead.")
        return subprocess.call(["adb", "-s", lk.serial, "shell", f"su -c '{CHROOT_ENTER}'"])
    print("The tablet's Linux console is not reachable. Set Linux up with: tablet linux install "
          "(then add this PC's key: tablet linux key). Check: tablet doctor", file=sys.stderr)
    return 1


def run_in_linux(argv, adb=None, target=None):
    """Run a command in the tablet's Linux. Remote action first; on a rooted tablet, adb + chroot as the fallback."""
    adb = adb or adb_mod.Adb()
    lk = link.connect(target, adb)
    try:
        result = lk.action("run", argv=list(argv))
        if result.get("success") or not lk.serial:
            print(result.get("message", ""))
            return 0 if result.get("success") else 1
        message = result.get("message", "")
    except link.LinkError:
        message = ""
        if not lk.serial:
            raise
    if not adb.has_root(lk.serial):
        print(message or "The tablet did not answer.", file=sys.stderr)
        return 1
    done = adb.run("shell", chroot_command(argv), serial=lk.serial, timeout=300)
    print(done.out.strip())
    return done.rc


def forget_host(ip):
    if not re.match(r"^[A-Za-z0-9._:-]{1,64}$", ip):
        print("Usage: tablet forget-host <ip>", file=sys.stderr)
        return 2
    known = config.path("known_hosts")
    if not os.path.exists(known):
        print(f"No pinned key for {ip}.")
        return 0
    if shutil.which("ssh-keygen"):
        subprocess.run(["ssh-keygen", "-f", known, "-R", ip], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       stdin=subprocess.DEVNULL)
    with open(known, encoding="utf-8") as handle:
        kept = [line for line in handle if line.split(" ")[0].split(",")[0] not in (ip, f"[{ip}]:22")]
    config.write_private(known, "".join(kept))
    print(f"Forgot the pinned host key for {ip}.")
    return 0
