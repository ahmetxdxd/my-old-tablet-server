"""Thin `adb` wrapper: the one place that spawns adb. Argv lists only, never a shell string.

Plain adb is used for discovery, `install`, pushing payloads, the unpack intent, logcat and
the `terminal` / `run` fallbacks. Everything that acts on the tablet goes through `link`.
"""

import os
import re
import socket
import subprocess
from collections import namedtuple

PACKAGE = "com.mytabletserver.panel"
LINUX_DIR = "/data/local/linux"
TABLET_PORT = 5057
DEFAULT_TIMEOUT = 30

Result = namedtuple("Result", "rc out err")
AdbDevice = namedtuple("AdbDevice", "serial state")


class AdbError(Exception):
    pass


def subprocess_runner(argv, timeout, stdin_bytes=None):
    """Run argv, return Result(rc, stdout, stderr) with CR stripped (Windows adb ends lines in CRLF)."""
    try:
        done = subprocess.run(argv, input=stdin_bytes, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              stdin=None if stdin_bytes is not None else subprocess.DEVNULL, timeout=timeout)
    except FileNotFoundError:
        return Result(127, "", f"{argv[0]}: command not found")
    except subprocess.TimeoutExpired:
        return Result(124, "", f"timed out after {timeout}s")
    except OSError as exc:
        return Result(126, "", str(exc))
    decode = lambda raw: raw.decode("utf-8", "replace").replace("\r", "")  # noqa: E731
    return Result(done.returncode, decode(done.stdout), decode(done.stderr))


# One combined `adb shell` per device: sections start with a "@@name" marker line.
PROBE_SCRIPT = "; ".join([
    "echo @@model; getprop ro.product.model",
    "echo @@android; getprop ro.build.version.release",
    "echo @@cap; cat /sys/class/power_supply/battery/capacity 2>/dev/null",
    "echo @@level; dumpsys battery 2>/dev/null | grep -i level",
    "echo @@bstat; cat /sys/class/power_supply/battery/status 2>/dev/null",
    "echo @@temp; cat /sys/class/power_supply/battery/temp 2>/dev/null",
    "echo @@ip; ip -4 addr show wlan0 2>/dev/null",
    "echo @@size; wm size 2>/dev/null",
    f"echo @@linux; [ -d {LINUX_DIR} ] && echo yes",
    f"echo @@app; pm list packages {PACKAGE} 2>/dev/null",
    f"echo @@appver; dumpsys package {PACKAGE} 2>/dev/null | grep versionName",
    "echo @@root; su -c id 2>/dev/null",
])

# The cheap check behind find_tablet(): has our chroot, has our app.
OWNERSHIP_SCRIPT = f"[ -d {LINUX_DIR} ] && echo linux; pm list packages {PACKAGE} 2>/dev/null"

DeviceInfo = namedtuple("DeviceInfo", "serial model android battery battery_status temp_c ip size linux app "
                                      "app_version root")


def parse_sections(text):
    sections, name = {}, None
    for line in text.splitlines():
        if line.startswith("@@"):
            name = line[2:].strip()
            sections[name] = []
        elif name is not None:
            sections[name].append(line)
    return {key: "\n".join(lines).strip() for key, lines in sections.items()}


def _parse_battery(sections):
    cap = sections.get("cap", "")
    if cap.isdigit():
        return int(cap)
    match = re.search(r"level:\s*(\d+)", sections.get("level", ""))
    return int(match.group(1)) if match else None


def _parse_ip(text):
    match = re.search(r"inet\s+(\d+\.\d+\.\d+\.\d+)", text)
    return match.group(1) if match else ""


def _parse_size(text):
    match = re.search(r"(\d{3,5})x(\d{3,5})", text.split("Override size", 1)[-1] if "Override size" in text else text)
    return (int(match.group(1)), int(match.group(2))) if match else None


def parse_probe(serial, text):
    s = parse_sections(text)
    temp = s.get("temp", "")
    version = re.search(r"versionName=(\S+)", s.get("appver", ""))
    return DeviceInfo(
        serial=serial, model=s.get("model", "") or "Android device", android=s.get("android", "") or "?",
        battery=_parse_battery(s), battery_status=s.get("bstat", "") or "?",
        temp_c=int(temp) / 10.0 if temp.lstrip("-").isdigit() else None,
        ip=_parse_ip(s.get("ip", "")), size=_parse_size(s.get("size", "")),
        linux=s.get("linux", "") == "yes", app=PACKAGE in s.get("app", ""),
        app_version=version.group(1) if version else "", root="uid=0" in s.get("root", ""))


def is_port_free(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def free_port(preferred=None):
    if preferred and is_port_free(preferred):
        return preferred
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Adb:
    def __init__(self, runner=None, binary="adb"):
        self.runner = runner or subprocess_runner
        self.binary = binary

    # --- plumbing ---------------------------------------------------------------------------------
    def run(self, *args, serial=None, timeout=DEFAULT_TIMEOUT, stdin_bytes=None):
        argv = [self.binary] + (["-s", serial] if serial else []) + [str(a) for a in args]
        return self.runner(argv, timeout, stdin_bytes)

    def available(self):
        return self.run("version", timeout=10).rc == 0

    def shell(self, serial, command, timeout=DEFAULT_TIMEOUT):
        return self.run("shell", command, serial=serial, timeout=timeout)

    # --- discovery --------------------------------------------------------------------------------
    def devices(self):
        """All devices adb knows, with their state (device / unauthorized / offline)."""
        result = self.run("devices", timeout=15)
        found = []
        for line in result.out.splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 2 and parts[1] in ("device", "unauthorized", "offline"):
                found.append(AdbDevice(parts[0], parts[1]))
        return found

    def ready_serials(self):
        return [d.serial for d in self.devices() if d.state == "device"]

    def probe(self, serial):
        return parse_probe(serial, self.shell(serial, PROBE_SCRIPT, timeout=40).out)

    def ownership(self, serial):
        """(has_linux, has_app) in a single adb call."""
        out = self.shell(serial, OWNERSHIP_SCRIPT, timeout=15).out
        return "linux" in out.split(), PACKAGE in out

    def has_root(self, serial):
        return "uid=0" in self.shell(serial, "su -c id", timeout=25).out

    # --- forwarding -------------------------------------------------------------------------------
    def forward_list(self, serial=None):
        """[(serial, local_port, remote_port)] of `tcp:` forwards."""
        entries = []
        for line in self.run("forward", "--list", timeout=10).out.splitlines():
            match = re.match(r"^(\S+)\s+tcp:(\d+)\s+tcp:(\d+)$", line.strip())
            if match and (serial is None or match.group(1) == serial):
                entries.append((match.group(1), int(match.group(2)), int(match.group(3))))
        return entries

    def ensure_forward(self, serial, remote_port, preferred_local=None):
        """Local port forwarded to `remote_port` of that device; reuses an existing identical forward."""
        for _, local, remote in self.forward_list(serial):
            if remote == remote_port:
                return local
        local = free_port(preferred_local)
        result = self.run("forward", f"tcp:{local}", f"tcp:{remote_port}", serial=serial, timeout=15)
        if result.rc != 0:
            raise AdbError(f"adb forward failed: {(result.err or result.out).strip()}")
        return local

    def reverse(self, serial, port):
        result = self.run("reverse", f"tcp:{port}", f"tcp:{port}", serial=serial, timeout=15)
        if result.rc != 0:
            raise AdbError(f"adb reverse failed: {(result.err or result.out).strip()}")

    def remove_reverse(self, serial, port):
        self.run("reverse", "--remove", f"tcp:{port}", serial=serial, timeout=10)

    def remove_forward(self, serial, local_port):
        self.run("forward", "--remove", f"tcp:{local_port}", serial=serial, timeout=10)

    # --- files and apps ---------------------------------------------------------------------------
    def install(self, serial, apk):
        # Old tablets optimise a big APK (50 MB games) for many minutes before adb answers
        result = self.run("install", "-r", apk, serial=serial, timeout=1200)
        ok = "Success" in result.out
        return ok, (result.out + result.err).strip()[-300:]

    def push(self, serial, local, remote, timeout=900):
        result = self.run("push", local, remote, serial=serial, timeout=timeout)
        if result.rc != 0:
            raise AdbError(f"could not copy {os.path.basename(local.rstrip('/.'))}: {(result.err or result.out).strip()[-200:]}")

    def packages(self, serial):
        out = self.shell(serial, "pm list packages", timeout=30).out
        return {line.split(":", 1)[1].strip() for line in out.splitlines() if line.startswith("package:")}


# --- the "which device is ours" rule ----------------------
def find_tablets(adb):
    """Serials of every attached device that is ours: chroot holders first, then app holders.

    Never "the first device" and never a guess from the model name: a phone on the same USB bus
    is not touched.
    """
    with_linux, with_app = [], []
    for serial in adb.ready_serials():
        has_linux, has_app = adb.ownership(serial)
        if has_linux:
            with_linux.append(serial)
        elif has_app:
            with_app.append(serial)
    return with_linux + with_app


def find_tablet(adb):
    tablets = find_tablets(adb)
    return tablets[0] if tablets else None


def resolve_serial(adb, explicit=None):
    """An explicit choice that is attached wins; otherwise the rule above."""
    ready = adb.ready_serials()
    if explicit and not explicit.startswith("wifi:") and explicit in ready:
        return explicit
    return find_tablet(adb)


def pick_install_target(adb, explicit=None):
    """For install: explicit/ours, else the only device; clear errors otherwise."""
    ready = adb.ready_serials()
    if explicit:
        if explicit in ready:
            return explicit
        raise AdbError(f"Device {explicit} is not connected.")
    ours = find_tablets(adb)
    if len(ours) == 1:
        return ours[0]
    if len(ours) > 1:
        raise AdbError(f"More than one of our tablets is connected ({', '.join(ours)}). Choose one: tablet -s <serial> ...")
    if not ready:
        raise AdbError("No tablet found. Connect it with USB and enable USB debugging.")
    if len(ready) > 1:
        raise AdbError(f"More than one Android device is connected ({', '.join(ready)}) and none is set up yet. "
                       "Choose one: tablet -s <serial> install")
    return ready[0]
