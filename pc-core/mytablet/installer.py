"""install / update / uninstall: ONE path for rooted and non-rooted tablets.

Bootstrap is plain adb (APK, payloads, unpack intent); everything after the server is up goes
through the signed link (`set_clock`, `linux`, `debloat`, store items). All questions are asked
up front by `Installer.plan()`; `execute()` never prompts.
"""

import datetime
import glob
import json
import os
import re
import shutil
import tarfile
import time
from dataclasses import dataclass, field

from . import adb as adb_mod
from . import config, debloat, devices, link, paths, shortcuts, store

PACKAGE = adb_mod.PACKAGE
DROP = "/sdcard/MyTabletServer"
UNPACK_COMMAND = f"am startservice -n {PACKAGE}/.RuntimeService --ez unpack true"
RUNTIME_FILES = ("busybox-armv7", "python-armv7.tar.gz", "numpy-armv7.tar.gz")
SSH_KEY_FILES = ("id_ed25519.pub", "id_rsa.pub", "id_ecdsa.pub")
HEALTH_ATTEMPTS = 80
HEALTH_SLEEP = 3
RESEND_EVERY = 10          # repeat the unpack intent: Android may kill the first start after an app update
ZONE_RE = re.compile(r"^[A-Za-z0-9_+-]+(/[A-Za-z0-9_+-]+)*$")
PANEL_EXCLUDES = ("tests", "__pycache__")


class InstallError(Exception):
    pass


@dataclass
class InstallOptions:
    update: bool = False
    yes: bool = False
    force: bool = False
    linux: object = None        # None = ask (rooted only), True / False = decided by a flag
    hermes: bool = True
    apps: bool = False                  # copies of the store apps on the tablet: only when asked for
    debloat: object = None      # None = ask
    serial: object = None
    open_panel: bool = True
    wait_attempts: int = HEALTH_ATTEMPTS


@dataclass
class Plan:
    serial: str
    model: str
    android: str
    rooted: bool
    existing_linux: bool
    update: bool
    apk: str
    payloads: list = field(default_factory=list)       # names shown to the user, in push order
    hermes: bool = False
    apps: bool = False
    install_linux: bool = False
    wipe_linux: bool = False
    debloat: bool = False
    open_panel: bool = True
    ssh_key: object = None
    utc_offset_min: object = None
    notes: list = field(default_factory=list)
    wait_attempts: int = HEALTH_ATTEMPTS
    rootfs: object = None
    tablet_ip: str = ""
    tablet_offset: object = None


# --- pure helpers (unit tested) ----------------------------------------------------------------------
def offset_minutes(text):
    """'+0530' -> 330, '-0300' -> -180."""
    match = re.match(r"^([+-])(\d{2})(\d{2})$", text.strip())
    if not match:
        return None
    minutes = int(match.group(2)) * 60 + int(match.group(3))
    return -minutes if match.group(1) == "-" else minutes


def build_config(token, pc_address, pc_offset, tablet_offset, agent_port=5056):
    """The pairing file the app merges: token always, PC address when known, clock offset when zones differ."""
    data = {"token": token}
    if pc_address:
        data["pc_url"] = f"http://{pc_address}:{agent_port}"
    if pc_offset is not None and tablet_offset is not None and pc_offset != tablet_offset:
        data["utc_offset_min"] = pc_offset
    return data


def build_panel_archive(root, dest):
    """panel.tar.gz = contents of android/server/ (no tests / caches) + the store catalog at its top level."""
    source = os.path.join(root, "android", "server")
    if not os.path.isdir(source):
        raise InstallError("android/server/ is missing from this checkout; re-clone the repository.")
    names = []
    with tarfile.open(dest, "w:gz") as archive:
        for folder, dirs, files in os.walk(source):
            dirs[:] = sorted(d for d in dirs if d not in PANEL_EXCLUDES)
            for name in sorted(files):
                if name.endswith(".pyc"):
                    continue
                full = os.path.join(folder, name)
                arcname = os.path.relpath(full, source).replace(os.sep, "/")
                archive.add(full, arcname=arcname, recursive=False)
                names.append(arcname)
        catalog = os.path.join(root, "android", "store", "catalog.json")
        if os.path.exists(catalog):
            archive.add(catalog, arcname="catalog.json", recursive=False)
            names.append("catalog.json")
    return names


def find_ssh_key(home=None):
    home = home or os.path.expanduser("~")
    for name in SSH_KEY_FILES:
        key = os.path.join(home, ".ssh", name)
        try:
            with open(key, encoding="utf-8") as handle:
                line = handle.readline().strip()
        except OSError:
            continue
        if line.startswith("ssh-") or line.startswith("ecdsa-"):
            return line
    return None


def host_zone():
    """IANA zone name of this PC when it can be found; 'UTC' otherwise."""
    candidates = [os.environ.get("TZ", "")]
    try:
        link_target = os.readlink("/etc/localtime")
        candidates.append(link_target.split("zoneinfo/", 1)[-1])
    except OSError:
        pass
    try:
        with open("/etc/timezone", encoding="utf-8") as handle:
            candidates.append(handle.read().strip())
    except OSError:
        pass
    if os.name == "nt":       # Windows has its own zone names: a fixed offset from UTC (its sign is the other way round)
        minutes = datetime.datetime.now().astimezone().utcoffset().total_seconds() / 60
        if minutes % 60 == 0 and minutes:
            candidates.append(f"Etc/GMT{-int(minutes // 60):+d}")
    return next((c for c in candidates if c and ZONE_RE.match(c)), "UTC")


def find_rootfs(root):
    matches = sorted(glob.glob(os.path.join(root, "android", "store", "runtime", "alpine-minirootfs-*-armv7.tar.gz")))
    return matches[-1] if matches else None


def pick_apk(root):
    apk = os.path.join(root, "android", "MyTabletServer.apk")
    if not os.path.exists(apk):
        raise InstallError("No app found: android/MyTabletServer.apk is missing. Build it with android/app/build.sh.")
    return apk


# --- the installer --------------------------------------------------------------------------------------
class Installer:
    def __init__(self, adb=None, ask=None, say=print, sleep=time.sleep, root=None, pc_address=None,
                 zone=None, pc_offset=None, link_factory=None, ssh_key=None, tmp_factory=None):
        self.adb = adb or adb_mod.Adb()
        self.ask = ask or (lambda question, default: default)
        self.say = say
        self.sleep = sleep
        self.root = root or paths.REPO_ROOT
        self.pc_address = pc_address or devices.local_address
        self.zone = zone or host_zone
        self.pc_offset = pc_offset if pc_offset is not None else (lambda: offset_minutes(time.strftime("%z")))
        self.link_factory = link_factory or (lambda serial: link.usb_link(self.adb, serial, config.token()))
        self.ssh_key = ssh_key or find_ssh_key
        self.tmp_factory = tmp_factory or config.private_temp_dir

    # ---- planning (all questions are asked here) --------------------------------------------------
    def plan(self, opts):
        try:
            serial = adb_mod.pick_install_target(self.adb, opts.serial)
        except adb_mod.AdbError as exc:
            raise InstallError(str(exc))
        info = self.adb.probe(serial)
        apk = pick_apk(self.root)
        for name in RUNTIME_FILES:
            if not os.path.exists(os.path.join(self.root, "android", "store", "runtime", name)):
                raise InstallError(f"android/store/runtime/{name} is missing. Re-clone the repository.")
        plan = Plan(serial=serial, model=info.model, android=info.android, rooted=info.root,
                    existing_linux=info.linux, update=opts.update, apk=apk,
                    open_panel=opts.open_panel, wait_attempts=opts.wait_attempts)
        self._decide_linux(plan, opts)
        self._decide_debloat(plan, opts)
        plan.hermes = opts.hermes and os.path.isdir(os.path.join(self.root, "android", "store", "hermes"))
        plan.apps = opts.apps
        plan.ssh_key = self.ssh_key() if (plan.install_linux or (plan.update and plan.existing_linux)) else None
        plan.tablet_ip = info.ip
        plan.tablet_offset = tablet_offset = self._tablet_offset(serial)
        pc_offset = self.pc_offset()
        if tablet_offset is not None and pc_offset is not None and tablet_offset != pc_offset:
            plan.utc_offset_min = pc_offset
            plan.notes.append("The tablet's clock zone differs from this PC; the panel will show the PC's time "
                              "(Android's own clock needs Settings > Date & time).")
        plan.payloads = self._payload_names(plan)
        return plan

    def _decide_linux(self, plan, opts):
        if opts.update:
            return
        if not plan.rooted:
            # proot: optional and about 30 MB, so asked with "no" as the answer for -y
            wants = opts.linux
            if wants is None:
                wants = False if opts.yes else self.ask(
                    "Install Linux (Alpine with SSH and tmux; works without root, about 30 MB)?", False)
            if wants:
                plan.install_linux = True
                plan.rootfs = find_rootfs(self.root)
                if not plan.rootfs:
                    raise InstallError("android/store/runtime/alpine-minirootfs-*-armv7.tar.gz is missing. Re-clone the repository, or use --no-linux.")
            return
        wants = opts.linux
        if wants is None:
            wants = True if opts.yes else self.ask("Install the Linux server component (SSH, tmux, cron; needs root)?", True)
        if not wants:
            return
        rootfs = find_rootfs(self.root)
        if not rootfs:
            raise InstallError("android/store/runtime/alpine-minirootfs-*-armv7.tar.gz is missing. Re-clone the repository, or use --no-linux.")
        if plan.existing_linux:
            confirmed = opts.force or (not opts.yes and self.ask(
                "An existing Linux system (/data/local/linux) was found. It will be WIPED and set up again. Continue?", False))
            if not confirmed:
                plan.notes.append("Existing /data/local/linux kept" + (" (-y never wipes it; use --force)." if opts.yes else "."))
                return
            plan.wipe_linux = True
        plan.install_linux = True
        plan.rootfs = rootfs

    def _decide_debloat(self, plan, opts):
        if opts.update:
            return
        if opts.debloat is None:
            plan.debloat = True if opts.yes else self.ask(
                "Freeze 60+ bloatware apps (reversible: tablet uninstall re-enables them)?", False)
        else:
            plan.debloat = bool(opts.debloat)

    def _tablet_offset(self, serial):
        return offset_minutes(self.adb.shell(serial, "date +%z", timeout=10).out)

    def _payload_names(self, plan):
        names = list(RUNTIME_FILES) + ["panel.tar.gz", "config.json"]
        if plan.hermes:
            names.append("hermes/")
        if plan.install_linux:
            names.append("rootfs.tar.gz")
        if self._screensavers_dir():
            names.append("Screensavers/")
        if plan.apps and store.apps_to_copy(self.root):
            names.append("apps/")
        return names

    def _screensavers_dir(self):
        path = os.path.join(self.root, "extras", "screensavers")
        return path if os.path.isdir(path) else None

    # ---- execution (never prompts) ------------------------------------------------------------------------
    def execute(self, plan):
        warnings = list(plan.notes)
        tmp = self.tmp_factory()
        try:
            # Ask before the app is replaced: reinstalling it stops the server that knows the answer
            push_hermes = plan.hermes and self._hermes_needs_push(plan)
            self._install_app(plan)
            warnings += self._push_payloads(plan, tmp, push_hermes)
            lk = self._start_runtime(plan)
            lines = self._configure_tablet(plan, lk, warnings)
        finally:
            _remove_tree(tmp)
        return self._summary(plan, lines, warnings)

    def _install_app(self, plan):
        self.say(f"Installing the app on {plan.model} ({plan.serial})...")
        ok, detail = self.adb.install(plan.serial, plan.apk)
        if not ok:
            raise InstallError(f"Could not install the app: {detail}")

    def _push_payloads(self, plan, tmp, push_hermes):
        """Copies the runtime and the chosen extras. Returns warnings."""
        serial = plan.serial
        staged = []
        self.adb.shell(serial, f"mkdir -p {DROP}")
        runtime_dir = os.path.join(self.root, "android", "store", "runtime")
        panel = os.path.join(tmp, "panel.tar.gz")
        build_panel_archive(self.root, panel)
        pairing = os.path.join(tmp, "config.json")
        tablet_ip = plan.tablet_ip or self._tablet_ip(serial)
        config.write_private(pairing, json.dumps(build_config(
            config.token(), self.pc_address(tablet_ip or "1.1.1.1"), self.pc_offset(), plan.tablet_offset)) + "\n")
        self.say("Copying the runtime to the tablet...")
        for name in RUNTIME_FILES:
            self.adb.push(serial, os.path.join(runtime_dir, name), f"{DROP}/{name}")
        self.adb.push(serial, panel, f"{DROP}/panel.tar.gz")
        self.adb.push(serial, pairing, f"{DROP}/config.json")
        if push_hermes:
            self.say("Copying Hermes Agent...")
            self.adb.shell(serial, f"rm -r {DROP}/hermes; mkdir -p {DROP}/hermes")
            self.adb.push(serial, os.path.join(self.root, "android", "store", "hermes") + "/.", f"{DROP}/hermes/")
        if plan.install_linux and plan.rooted:
            self.say("Copying the Linux root file system (large)...")
            self.adb.push(serial, plan.rootfs, f"{DROP}/rootfs.tar.gz")
        elif plan.install_linux:
            from . import linuxenv     # proot, root filesystem and the Alpine packages
            staged = linuxenv.stage_over_usb(self.adb, serial, self.root, False, self.say)
        elif not plan.rooted and os.path.exists(os.path.join(runtime_dir, "proot-armv7")):
            # Small; an installed proot Linux takes a newer build from here on its next start
            self.adb.push(serial, os.path.join(runtime_dir, "proot-armv7"), f"{DROP}/proot-armv7")
        self._push_screensavers(plan)
        if plan.apps:
            store.sync_apps(self.adb, serial, root=self.root, say=self.say)
        return staged

    def _tablet_ip(self, serial):
        out = self.adb.shell(serial, "getprop dhcp.wlan0.ipaddress", timeout=10).out.strip()
        return out if config.IP_RE.match(out) else ""

    def _hermes_needs_push(self, plan):
        if not plan.update:
            return True
        try:
            health = self.link_factory(plan.serial).health() or {}
        except (link.LinkError, adb_mod.AdbError):
            return True
        wanted = next((i.get("version") for i in store.load_catalog()["items"] if i["id"] == "hermes"), None)
        return not (health.get("hermes") and health.get("hermes") == wanted)

    def _push_screensavers(self, plan):
        source = self._screensavers_dir()
        if not source or plan.update:
            return
        have = self.adb.shell(plan.serial, "ls /sdcard/Screensavers 2>/dev/null", timeout=10).out.strip()
        if not have:
            self.say("Copying the screensaver videos...")
            self.adb.shell(plan.serial, "mkdir -p /sdcard/Screensavers")
            self.adb.push(plan.serial, source + "/.", "/sdcard/Screensavers/")

    def _start_runtime(self, plan):
        self.say("Starting the server on the tablet...")
        lk = self.link_factory(plan.serial)
        for attempt in range(plan.wait_attempts):
            if attempt % RESEND_EVERY == 0:
                self.adb.shell(plan.serial, UNPACK_COMMAND, timeout=20)
            try:
                if lk.health():
                    return lk
            except link.LinkError:
                pass
            self.sleep(HEALTH_SLEEP)
        raise InstallError("The server did not start. See the log: tablet doctor, or adb shell cat " + DROP + "/panel.log")

    def _configure_tablet(self, plan, lk, warnings):
        lines = {"linux": "Linux server: not installed", "extras": ""}
        extras = []
        self._safe(warnings, "set the clock", lambda: lk.action_or_raise("set_clock", epoch=int(time.time()), zone=self.zone()))
        if plan.install_linux:
            self.say("Installing the Linux server component (a few minutes)...")
            self._safe(warnings, "install Linux", lambda: self._install_linux(plan, lk))
            lines["linux"] = "Linux server: installed" + (" (SSH key sent)" if plan.ssh_key else " (no SSH key found on this PC)")
        elif plan.existing_linux:
            self._safe(warnings, "start Linux", lambda: lk.action_or_raise("linux", op="start"))
            if plan.update and plan.ssh_key:
                self._safe(warnings, "refresh the SSH key", lambda: self._send_ssh_key(lk, plan.ssh_key))
            lines["linux"] = "Linux server: kept as it was"
        elif not plan.rooted:
            there = self._safe(warnings, "read the Linux state", lambda: lk.action("linux", op="status"), quiet=True)
            lines["linux"] = ("Linux (no root): kept as it was" if ((there or {}).get("data") or {}).get("installed")
                              else "Linux: not installed (add it any time: tablet linux install)")
        if plan.debloat:
            self.say("Freezing bloatware...")
            if plan.rooted:
                self._safe(warnings, "debloat", lambda: lk.action_or_raise("debloat"))
            else:       # the app cannot freeze apps without root; the adb shell user can
                self._safe(warnings, "debloat", lambda: debloat.apply(self.adb, plan.serial, say=self.say))
            extras.append("bloatware frozen")
        if plan.hermes:
            extras.append(self._finish_hermes(lk, warnings))
        if plan.open_panel:
            self._safe(warnings, "open the panel", lambda: lk.action_or_raise("open_panel"), quiet=True)
        lines["extras"] = "Extras: " + (", ".join(e for e in extras if e) or "none")
        return lines

    def _install_linux(self, plan, lk):
        if not plan.rooted:        # proot takes the key with the install: SSH starts key-only
            lk.action_or_raise("linux", op="install", **({"key": plan.ssh_key} if plan.ssh_key else {}))
            lk.wait_job(progress=self.say, sleep=self.sleep)
            return
        lk.action_or_raise("linux", op="install")
        lk.wait_job(progress=self.say, sleep=self.sleep)
        if plan.ssh_key:
            self._send_ssh_key(lk, plan.ssh_key)

    @staticmethod
    def _send_ssh_key(lk, key):
        lk.action_or_raise("linux", op="ssh_key", key=key)
        lk.action_or_raise("linux", op="harden")  # key present: password logins off

    def _finish_hermes(self, lk, warnings):
        """Hermes is unpacked by the app itself; ask the store for it when it did not arrive."""
        running = False
        for _ in range(HEALTH_ATTEMPTS):
            health = lk.health() or {}
            running = bool(health.get("job_running"))
            if health.get("hermes") and not running:
                return f"Hermes {health['hermes']}"
            if not running:
                break
            self.sleep(HEALTH_SLEEP)
        if running:
            # The app is still unpacking the bundle (slow tablets take several minutes): follow it
            # instead of asking for a second install, which the store refuses.
            self.say("Hermes is still being set up on the tablet...")
            self._safe(warnings, "finish Hermes", lambda: lk.wait_job(progress=self.say, sleep=self.sleep))
        else:
            self._safe(warnings, "install Hermes", lambda: (lk.action_or_raise("store_install", id="hermes"),
                                                            lk.wait_job(progress=self.say, sleep=self.sleep)))
        health = lk.health() or {}
        return f"Hermes {health['hermes']}" if health.get("hermes") else "Hermes not installed (retry: tablet store install hermes)"

    def _safe(self, warnings, what, work, quiet=False):
        try:
            return work()
        except (link.LinkError, adb_mod.AdbError) as exc:
            if not quiet:
                warnings.append(f"Could not {what}: {exc}")

    def _summary(self, plan, lines, warnings):
        verb = "updated" if plan.update else "installed"
        out = [f"Tablet: {plan.model} (Android {plan.android}), {plan.serial}, root: {'yes' if plan.rooted else 'no'}",
               f"App: {verb}, server running",
               lines["linux"], lines["extras"],
               "Next: tablet ui (dashboard), tablet doctor (check), tablet status"]
        return out + [f"Note: {w}" for w in warnings]


def _remove_tree(path):
    shutil.rmtree(path, ignore_errors=True)


# --- uninstall ----------------------------------------------------------------------------------------------
def debloat_packages():
    return debloat.listed_packages()


def restore_script(packages):
    """Shell script that re-enables every app the debloater froze (only those installed).

    It is pushed as a file: old adbd versions refuse shell commands longer than 4 KB.
    """
    return debloat.restore_script(packages)


class Uninstaller:
    def __init__(self, adb=None, say=print, link_factory=None, service_module=None):
        self.adb = adb or adb_mod.Adb()
        self.say = say
        self.link_factory = link_factory or (lambda serial: link.usb_link(self.adb, serial, config.token()))
        self.service = service_module

    def run(self, serial_hint=None, keep_config=False):
        """Returns (tablet_cleaned, lines)."""
        lines = []
        serial = adb_mod.resolve_serial(self.adb, serial_hint)
        cleaned = self._clean_tablet(serial, lines) if serial else False
        if not serial:
            lines.append("No tablet found on USB: nothing was removed from it. Connect it and run this again.")
        self._clean_pc(lines)
        if cleaned and not keep_config:
            _remove_tree(config.config_dir())
            lines.append("Settings removed (~/.config/my-tablet-server).")
        elif not cleaned:
            lines.append("Kept ~/.config/my-tablet-server: it holds the pairing token needed to finish on the tablet.")
        return cleaned, lines

    def _clean_tablet(self, serial, lines):
        ok = True
        try:
            lk = self.link_factory(serial)
            status = lk.status()
            if (status.get("linux") or {}).get("installed"):
                self.say("Removing the Linux system from the tablet...")
                lk.action_or_raise("linux", op="uninstall")
                lk.wait_job(progress=self.say)
        except link.LinkError as exc:
            ok = False
            lines.append(f"Could not remove the Linux component through the app ({exc}).")
        self._restore_apps(serial)
        lines.append("Apps frozen by the debloater were re-enabled.")
        self.adb.run("uninstall", PACKAGE, serial=serial, timeout=60)
        self.adb.shell(serial, f"rm -r {DROP}", timeout=30)
        for _, local, remote in self.adb.forward_list(serial):
            if remote in (adb_mod.TABLET_PORT, 22, 4711):
                self.adb.remove_forward(serial, local)
        lines.append("App and its files removed from the tablet." if ok else "App removed; the Linux system may remain.")
        return ok

    def _restore_apps(self, serial):
        tmp = config.private_temp_dir()
        try:
            script = os.path.join(tmp, "restore.sh")
            with open(script, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(restore_script(debloat_packages()))
            self.adb.push(serial, script, RESTORE_REMOTE)
            runner = f"su -c 'sh {RESTORE_REMOTE}'" if self.adb.has_root(serial) else f"sh {RESTORE_REMOTE}"
            self.adb.shell(serial, runner, timeout=180)
            self.adb.shell(serial, f"rm -f {RESTORE_REMOTE}", timeout=10)
        finally:
            _remove_tree(tmp)

    def _clean_pc(self, lines):
        if self.service:
            self.service.uninstall()
        shortcuts.remove()
        lines.append("PC service, shortcuts and the ~/.local/bin/tablet link removed. The repository folder stays.")
        lines.append("Not reverted: Android settings changed by the debloater (animation speed, Wi-Fi sleep policy).")
