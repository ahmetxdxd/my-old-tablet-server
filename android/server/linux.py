"""The optional Linux component: Alpine with sshd and tmux, on any tablet.

With root it is a chroot in /data/local/linux with OpenRC services. The privileged steps are the
shell scripts in sh/ (the proven ones from the old installer); this module stages their inputs,
runs them in order and checks the marker line each one prints, because `su` does not always pass
on exit codes. Without root the same Alpine runs through proot in the app's own folder
(userland.py); every public function here picks the right one.
"""

import os
import re
import secrets
import shutil
import time

import config
import root
import store
import userland
from common import ActionError, port_open
from features import debloat

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS_DIR = os.path.join(HERE, "sh")
ROOTFS_NAME = "rootfs.tar.gz"
SSH_PORT = 22
KEY_RE = re.compile(r"^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(?:256|384|521)|sk-ssh-ed25519@openssh\.com) "
                    r"[A-Za-z0-9+/=]{20,}( [\x21-\x7e ]{0,100})?$")
BOOT_SCRIPT = os.path.join(root.LINUX_ROOT, "boot.sh")
STEP_TIMEOUT = {"03_setup_rootfs.sh": 900, "default": 120}
_cache = {"time": 0.0, "installed": False}
CACHE_SECONDS = 20


# -- state -------------------------------------------------------------------------------
def installed():
    """True when the chroot's busybox exists. An app cannot always see /data/local, so root is asked too."""
    if not root.available():
        return userland.installed()
    if os.path.exists(root.BUSYBOX):
        return True
    if time.time() - _cache["time"] > CACHE_SECONDS:
        found = root.available() and root.run(["test", "-f", root.BUSYBOX], 10)[0]
        _cache.update(time=time.time(), installed=bool(found))
    return _cache["installed"]


def forget_cache():
    _cache["time"] = 0.0


def info():
    if not root.available():
        return userland.info()
    present = installed()
    ssh = present and port_open("127.0.0.1", SSH_PORT)    # without our chroot, port 22 is somebody else's
    return {"installed": present, "running": ssh, "ssh": ssh, "mode": "chroot", "port": SSH_PORT}


# -- staging -----------------------------------------------------------------------------
def runtime_busybox():
    path = os.path.join(config.FILES_DIR, "busybox") if config.FILES_DIR else ""
    return path if path and os.path.exists(path) else None


def sshd_policy(hardened):
    with open(os.path.join(SCRIPTS_DIR, "config", "sshd_config"), encoding="utf-8") as fh:
        text = fh.read()
    if hardened:
        text = text.replace("PasswordAuthentication yes", "PasswordAuthentication no")
        text = text.replace("PermitRootLogin yes", "PermitRootLogin prohibit-password")
    return text


def valid_key(key):
    if not KEY_RE.match(key or ""):
        raise ActionError("that does not look like an SSH public key (one line, e.g. ssh-ed25519 AAAA... name)")
    return key


def _write_private(path, text):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)


def fresh_stage():
    stage = os.path.join(config.private_dir(), "stage")
    shutil.rmtree(stage, ignore_errors=True)
    os.makedirs(stage, mode=0o700)
    os.makedirs(os.path.join(stage, "config"), mode=0o700)
    return stage


def stage_install_files(stage, key, zone):
    cfg = os.path.join(stage, "config")
    for name in ("motd", "bashrc", "hosts"):
        shutil.copy(os.path.join(SCRIPTS_DIR, "config", name), os.path.join(cfg, name))
    shutil.copytree(os.path.join(SCRIPTS_DIR, "chroot-bin"), os.path.join(stage, "bin"))
    _write_private(os.path.join(cfg, "sshd_config"), sshd_policy(bool(key)))
    _write_private(os.path.join(cfg, "authorized_keys"), (key + "\n") if key else "")
    _write_private(os.path.join(cfg, "timezone"), zone)
    password = secrets.token_urlsafe(24)
    _write_private(os.path.join(cfg, "root_password"), password)
    # Kept on the tablet only, for the owner who chose password logins by not giving a key
    _write_private(os.path.join(config.private_dir(), "linux_root_password"), password + "\n")


def run_script(name, stage, timeout=None, mount_master=False, marker=None):
    path = os.path.join(SCRIPTS_DIR, name)
    ok, out = root.run(["sh", path], timeout or STEP_TIMEOUT.get(name, STEP_TIMEOUT["default"]),
                       env={"STAGE": stage, "SCRIPTS": SCRIPTS_DIR}, mount_master=mount_master)
    if marker and marker not in out:
        raise ActionError(f"{name} did not finish: {out[-300:] or 'no output'}")
    return out


# -- rootfs ------------------------------------------------------------------------------
def find_rootfs(progress):
    """The Alpine rootfs: a file the PC dropped, else downloaded and checked against the catalog's checksum."""
    dropped = os.path.join(config.DROP_DIR, ROOTFS_NAME)
    if os.path.isfile(dropped):
        return dropped
    try:
        entry = store.find_item("rootfs")["files"][0]
        name, sha, remote = os.path.basename(entry["path"]), entry["sha256"], entry["path"]
    except (KeyError, IndexError):
        raise ActionError("The store catalog has no checksummed Linux root filesystem. Update the app with: tablet update")
    folder = os.path.join(config.DROP_DIR, "downloads")
    os.makedirs(folder, exist_ok=True)
    dest = os.path.join(folder, name)
    if not (os.path.isfile(dest) and store.sha256_of(dest) == sha):
        base = store.REPO_RAW.format(ref=store.load_catalog().get("ref", "main"))
        progress("Downloading the Linux root filesystem")
        store.fetch(base + remote, dest, sha,
                    lambda done, total: progress(f"Downloading the Linux root filesystem {done * 100 // total}%"))
    return dest


def extract_rootfs(tarball):
    busybox = runtime_busybox()
    if not busybox:
        raise ActionError("The runtime's busybox is missing, so the root filesystem cannot be unpacked.")
    ok, out = root.run([busybox, "tar", "-xzf", tarball, "-C", root.LINUX_ROOT], 600)
    if not ok:
        raise ActionError("Unpacking the root filesystem failed: " + out[-200:])
    root.run(["chmod", "755", root.LINUX_ROOT], 10)


# -- operations --------------------------------------------------------------------------
def install(progress, key="", zone="UTC"):
    """The whole installation (runs as a background job). Returns the final message."""
    if not root.available():
        return userland.install(progress, valid_key(key) if key else "")
    if installed():
        raise ActionError("Linux is already installed. Uninstall it first to start over.")
    key = valid_key(key) if key else ""
    progress("Getting the root filesystem")
    tarball = find_rootfs(progress)
    progress("Preparing")
    stage = fresh_stage()
    try:
        stage_install_files(stage, key, zone)
        run_script("00_clean_slate.sh", stage, marker="CLEAN_SLATE_OK")
        progress("Unpacking Linux")
        extract_rootfs(tarball)
        progress("Applying the thermal fix and the debloat")
        run_script("01_thermal_fix.sh", stage)
        ok, text = debloat.apply()
        if not ok:
            progress("Debloat skipped: " + text[:80])
        progress("Setting up Alpine (a few minutes)")
        run_script("03_setup_rootfs.sh", stage)
        progress("Setting up the terminal")
        run_script("04_setup_terminal.sh", stage)
        progress("Installing the boot hook")
        run_script("06_autoboot_hook.sh", stage)
        progress("Starting Linux")
        forget_cache()
        start()
    finally:
        shutil.rmtree(stage, ignore_errors=True)
        forget_cache()
    return "Linux installed" + (" (SSH key-only login)." if key else ". SSH password login is on: add your key to switch it off.")


def start():
    if not root.available():
        return userland.start()
    if not installed():
        raise ActionError("Linux is not installed.")
    ok, out = root.run(["sh", BOOT_SCRIPT], 120, mount_master=True)   # mounts must be visible to every session
    return ok, "Linux started." if ok else "Starting Linux failed: " + out[-200:]


def stop():
    if not root.available():
        return userland.stop()
    out = run_script("stop_linux.sh", config.private_dir(), 60, marker="LINUX_STOP_OK")
    return True, "Linux stopped (sshd, cron and tmux)."


def uninstall(progress=lambda text: None):
    if not root.available():
        return userland.uninstall(progress)
    progress("Re-enabling the debloated apps")
    ok, text = debloat.restore()
    if not ok:
        progress("Debloat restore: " + text[:80])
    progress("Removing Linux")
    stage = fresh_stage()
    try:
        out = run_script("uninstall_tablet.sh", stage, 300)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
        forget_cache()
    if "TABLET_UNINSTALL_OK" not in out:
        raise ActionError(out[-300:] or "The uninstall did not finish.")
    return "Linux removed. The boot hooks are gone; reboot once to clear leftovers."


def add_key_and_harden(key):
    """Adds the PC's key, then switches password logins off (07_harden_ssh.sh validates the config first)."""
    if not root.available():
        if not userland.installed():
            raise ActionError("Linux is not installed.")
        userland.add_key(valid_key(key))
        return _restart_userland("SSH key added; password logins are off.")
    if not installed():
        raise ActionError("Linux is not installed.")
    stage = fresh_stage()
    try:
        cfg = os.path.join(stage, "config")
        _write_private(os.path.join(cfg, "sshd_config"), sshd_policy(True))
        _write_private(os.path.join(cfg, "add_key"), valid_key(key) + "\n")
        out = run_script("07_harden_ssh.sh", stage)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    done = "Policy applied" in out
    return done, "SSH key added; password logins are off." if done else "sshd rejected the new policy: " + out[-200:]


def harden():
    """Password logins off, but only when a key exists: otherwise nobody could log in any more."""
    if not root.available():
        if not userland._has_key():
            raise ActionError("No SSH key is installed yet, so password logins would be the only way in. Add a key first.")
        return _restart_userland("SSH hardened: key-only login.")
    ok, keys = root.run(["cat", os.path.join(root.LINUX_ROOT, "root", ".ssh", "authorized_keys")], 10)
    if not ok or not any(KEY_RE.match(line.strip()) for line in keys.splitlines()):
        raise ActionError("No SSH key is installed yet, so password logins would be the only way in. Add a key first.")
    stage = fresh_stage()
    try:
        _write_private(os.path.join(stage, "config", "sshd_config"), sshd_policy(True))
        out = run_script("07_harden_ssh.sh", stage)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    done = "Policy applied" in out
    return done, "SSH hardened: key-only login." if done else "sshd rejected the new policy: " + out[-200:]


def retire_legacy():
    """Once per install of this version: stop what a version 2 install left running."""
    if not (root.available() and installed()) or config.load_config().get("legacy_retired"):
        return
    stage = config.private_dir()
    out = run_script("legacy_cleanup.sh", stage)
    if "LEGACY_CLEANUP_OK" in out:
        config.update_config(legacy_retired=True)


def _restart_userland(message):
    """The new sshd_config takes effect on the next start."""
    userland.write_sshd_config()
    if userland.running():
        userland.stop(remember=False)
        ok, text = userland.start()
        if not ok:
            return False, text
    return True, message


def run_in_chroot(argv, timeout=60):
    if not root.available():
        return userland.run(argv, timeout)
    if not installed():
        raise ActionError("Linux is not installed.")
    return root.chroot_run(argv, timeout)
