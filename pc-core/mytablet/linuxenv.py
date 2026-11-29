"""`tablet linux`: the tablet's Alpine Linux, with or without root.

Rooted tablets get a chroot with OpenRC; the others get the same Alpine through proot in the app's
own folder, with SSH on port 8022. Over USB the PC brings everything the tablet needs (root
filesystem, proot and the Alpine packages), so a tablet without Wi-Fi can be set up too.
"""

import argparse
import glob
import os
import sys

from . import adb as adb_mod
from . import alpine, link, paths

DROP = "/sdcard/MyTabletServer"
PACKAGE_DROP = DROP + "/linux-packages"


def runtime_file(root, pattern):
    matches = sorted(glob.glob(os.path.join(root, "android", "store", "runtime", pattern)))
    return matches[-1] if matches else None


def stage_over_usb(adb, serial, root, rooted, say=print):
    """Copy what the tablet's install step needs. Returns a list of warnings (never raises for packages)."""
    warnings = []
    rootfs = runtime_file(root, "alpine-minirootfs-*-armv7.tar.gz")
    if not rootfs:
        raise FileNotFoundError("android/store/runtime/alpine-minirootfs-*-armv7.tar.gz is missing. Re-clone the repository.")
    adb.shell(serial, f"mkdir -p {DROP}")
    say("Copying the Linux root file system...")
    adb.push(serial, rootfs, f"{DROP}/rootfs.tar.gz")
    if rooted:
        return warnings
    proot = runtime_file(root, "proot-armv7")
    if not proot:
        raise FileNotFoundError("android/store/runtime/proot-armv7 is missing. Rebuild it: android/store/runtime/proot/build.py")
    adb.push(serial, proot, f"{DROP}/proot-armv7")
    try:
        files = alpine.download(say=say)
    except (alpine.AlpineError, OSError) as exc:
        warnings.append(f"The Alpine packages could not be fetched ({exc}); the tablet will try to download them itself.")
        return warnings
    say(f"Copying {len(files)} Alpine packages...")
    adb.shell(serial, f"rm -r {PACKAGE_DROP} 2>/dev/null; mkdir -p {PACKAGE_DROP}")
    for path in files:
        adb.push(serial, path, f"{PACKAGE_DROP}/{os.path.basename(path)}")
    return warnings


def _status_line(info):
    if not info.get("installed"):
        return "Linux is not installed. Set it up with: tablet linux install"
    kind = "chroot, root" if info.get("mode") == "chroot" else "proot, no root"
    text = f"Linux is installed ({kind}); SSH on port {info.get('port', 22)} is " + ("up." if info.get("running") else "down.")
    if info.get("mode") == "proot" and not info.get("packages"):
        text += " The SSH server is missing: run tablet linux install again over USB or with Wi-Fi."
    if info.get("password"):
        text += " Password logins are on (the password is on the tablet's Linux card); add a key: tablet linux key"
    return text


def find_ssh_key():
    from .installer import find_ssh_key as find
    return find()


def main(rest):
    parser = argparse.ArgumentParser(prog="tablet linux", description=__doc__.split("\n\n")[0])
    parser.add_argument("op", nargs="?", default="status", choices=("status", "install", "start", "stop", "remove", "key"))
    parser.add_argument("-y", action="store_true", help="do not ask")
    args = parser.parse_args(rest)
    adb = adb_mod.Adb()
    lk = link.connect(None, adb)
    if args.op == "status":
        result = lk.action("linux", op="status")
        print(_status_line(result.get("data") or {}) if result.get("success") else result.get("message", "Failed."))
        return 0 if result.get("success") else 1
    if args.op in ("start", "stop"):
        result = lk.action("linux", op=args.op)
        print(result.get("message", ""))
        return 0 if result.get("success") else 1
    if args.op == "key":
        key = find_ssh_key()
        if not key:
            print("No SSH key on this PC. Make one with: ssh-keygen -t ed25519", file=sys.stderr)
            return 1
        lk.action_or_raise("linux", op="ssh_key", key=key)
        print("This PC's SSH key is on the tablet; password logins are off.")
        return 0
    if args.op == "remove":
        if not args.y and not _ask("Remove the tablet's Linux and everything in it?"):
            return 1
        lk.action_or_raise("linux", op="uninstall")
        lk.wait_job(progress=print)
        print("Linux removed.")
        return 0
    # install
    info = (lk.action("linux", op="status").get("data") or {})
    if info.get("installed") and info.get("packages", True):
        print(_status_line(info))
        return 0
    rooted = info.get("mode") == "chroot"
    if lk.serial:
        for warning in stage_over_usb(adb, lk.serial, paths.REPO_ROOT, rooted):
            print(warning, file=sys.stderr)
    else:
        print("Over Wi-Fi the tablet downloads Linux itself (about 10 MB).")
    key = find_ssh_key()
    lk.action_or_raise("linux", op="install", **({"key": key} if key and not rooted else {}))
    lk.wait_job(progress=print)
    if key and rooted:
        lk.action_or_raise("linux", op="ssh_key", key=key)
        lk.action_or_raise("linux", op="harden")
    final = lk.action("linux", op="status").get("data") or {}
    print(_status_line(final))
    if final.get("running"):
        print("Open the console with: tablet terminal")
    return 0


def _ask(question):
    if not sys.stdin.isatty():
        return False
    return input(f"{question} [y/N] ").strip().lower().startswith("y")

