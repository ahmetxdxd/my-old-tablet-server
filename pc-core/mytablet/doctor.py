"""End-to-end health checks: adb, device, root, Wi-Fi, temperature, battery, app, runtime, pairing, Linux."""

import json
import time
from collections import namedtuple

from . import adb as adb_mod
from . import config, link

Check = namedtuple("Check", "category status title detail fix")
HOT_C = 48
UNPACK = f"am startservice -n {adb_mod.PACKAGE}/.RuntimeService --ez unpack true"


def ok(category, title, detail="", fix=""):
    return Check(category, "ok", title, detail, fix)


def warn(category, title, detail="", fix=""):
    return Check(category, "warn", title, detail, fix)


def fail(category, title, detail="", fix=""):
    return Check(category, "fail", title, detail, fix)


def check_host(adb):
    if not adb.available():
        return [fail("ADB", "ADB not found", "The 'adb' command is missing on this PC.",
                     "Install it: sudo apt install adb / sudo pacman -S android-tools / winget install Google.PlatformTools")]
    return [ok("ADB", "ADB client installed", adb.run("version").out.splitlines()[0] if adb.run("version").out else "")]


def check_state(device):
    if device.state == "unauthorized":
        return [fail("Connection", f"Device unauthorized ({device.serial})", "USB debugging permission was not granted.",
                     "Unlock the tablet and tap 'Allow USB debugging' (tick 'Always allow').")]
    return [warn("Connection", f"Device offline ({device.serial})", "adb sees the device but it does not answer.",
                 "Unplug and re-plug the cable, or run: tablet doctor --fix")]


def check_hardware(info):
    checks = [ok("Connection", f"Device connected ({info.model})", f"Android {info.android}, serial {info.serial}")]
    checks.append(ok("Root", "Root access verified", "uid=0") if info.root else
                  warn("Root", "No root", "Everything works except a few root-only actions; Linux runs through proot.",
                       "Root is optional. Linux without root: tablet linux install"))
    checks.append(ok("Network", "Tablet Wi-Fi connected", f"IP address {info.ip}") if info.ip else
                  warn("Network", "Tablet Wi-Fi disconnected", "wlan0 has no IPv4 address.",
                       "Connect the tablet to Wi-Fi, or run: tablet wifi sync"))
    if info.temp_c is not None and info.temp_c >= HOT_C:
        checks.append(fail("Thermal", f"High temperature ({info.temp_c:.0f}C)", f"Above {HOT_C}C.",
                           "Turn the screen off (tablet screen off) and let it cool."))
    else:
        checks.append(ok("Thermal", "Temperature normal" + (f" ({info.temp_c:.0f}C)" if info.temp_c is not None else "")))
    if info.battery == 100:
        checks.append(warn("Battery", "Battery at 100%", "A constantly full battery ages (and swells) faster.",
                           "The service's battery guard keeps it between 45 and 80% (needs root): tablet service install"))
    elif info.battery is not None:
        checks.append(ok("Battery", f"Battery {info.battery}%"))
    return checks


def check_app(info):
    if info.app:
        return [ok("App", "App installed", f"version {info.app_version or 'unknown'}")]
    return [fail("App", "App not installed", "The tablet does not have the My Tablet Server app.", "Run: tablet install")]


def check_server(serial, adb, link_factory):
    """Runtime up, pairing valid, Linux state: three questions to the tablet server."""
    try:
        lk = link_factory(serial)
    except (link.LinkError, adb_mod.AdbError) as exc:
        return [fail("Runtime", "Cannot reach the tablet server", str(exc), "Run: tablet doctor --fix")]
    checks = []
    try:
        health = lk.health()
    except link.LinkError:
        health = None
    if not health:
        return [fail("Runtime", "Tablet server is not answering", "The app's runtime is not up.",
                     "Run: tablet doctor --fix  (it asks the app to start the server)")]
    checks.append(ok("Runtime", "Tablet server is running", f"Hermes {health.get('hermes') or 'not installed'}"))
    try:
        status = lk.status()
    except link.LinkError as exc:
        return checks + [fail("Pairing", "Pairing is not valid", str(exc), "Run: tablet panel pair  (or tablet update)")]
    checks.append(ok("Pairing", "Pairing valid", "signed status call accepted"))
    linux = status.get("linux") or {}
    if not status.get("root") and not linux.get("installed"):
        checks.append(ok("Linux", "Linux not installed", "Optional: tablet linux install"))
    elif not linux.get("installed"):
        checks.append(warn("Linux", "Linux component not installed", "The tablet is rooted but has no Linux system.",
                           "Optional: tablet install --force"))
    elif not linux.get("running"):
        checks.append(warn("Linux", "Linux installed but not running", "",
                           "Run: tablet doctor --fix" if status.get("root") else "Run: tablet linux start"))
    else:
        checks.append(ok("Linux", "Linux running", "SSH " + ("up" if linux.get("ssh") else "not answering")))
    return checks


def run_checks(adb=None, link_factory=None):
    adb = adb or adb_mod.Adb()
    link_factory = link_factory or (lambda serial: link.usb_link(adb, serial, config.token()))
    checks = check_host(adb)
    if checks[0].status == "fail":
        return checks
    devices = adb.devices()
    ours = set(adb_mod.find_tablets(adb)) if devices else set()
    shown = [d for d in devices if not ours or d.serial in ours]
    if not shown:
        wifi = link.remembered_wifi_link(config.token())
        if wifi:
            return checks + [ok("Connection", "Tablet reachable over Wi-Fi", wifi.label)] + _wifi_server_checks(wifi)
        return checks + [fail("Connection", "No tablet detected", "No adb device and no remembered Wi-Fi tablet answers.",
                              "Connect it with USB (USB debugging on), or: tablet devices scan")]
    for device in shown:
        if device.state != "device":
            checks += check_state(device)
            continue
        info = adb.probe(device.serial)
        checks += check_hardware(info) + check_app(info)
        if info.app:
            checks += check_server(device.serial, adb, link_factory)
    return checks


def _wifi_server_checks(lk):
    try:
        status = lk.status()
    except link.LinkError as exc:
        return [fail("Pairing", "Pairing is not valid", str(exc), "Reconnect USB and run: tablet update")]
    return [ok("Pairing", "Pairing valid", "signed status call accepted"),
            ok("Linux", "Linux " + ("running" if (status.get("linux") or {}).get("running") else "not running / not installed"))]


def summary(checks):
    return {"total": len(checks), "passed": sum(c.status == "ok" for c in checks),
            "warned": sum(c.status == "warn" for c in checks), "failed": sum(c.status == "fail" for c in checks)}


def to_json(checks):
    return json.dumps(dict(summary(checks), checks=[{"category": c.category, "status": c.status, "title": c.title,
                                                    "detail": c.detail, "fix": c.fix} for c in checks]), indent=2)


def format_text(checks):
    marks = {"ok": "[ OK ]", "warn": "[WARN]", "fail": "[FAIL]"}
    lines = []
    for c in checks:
        lines.append(f"{marks[c.status]} {c.title}")
        if c.detail:
            lines.append(f"       {c.detail}")
        if c.fix and c.status != "ok":
            lines.append(f"       Fix: {c.fix}")
    s = summary(checks)
    lines.append(f"\n{s['passed']} passed, {s['warned']} warnings, {s['failed']} failed")
    if s["warned"] or s["failed"]:
        lines.append("Tip: tablet doctor --fix tries the common repairs.")
    return "\n".join(lines)


def auto_fix(adb=None, say=print, sleep=time.sleep, link_factory=None):
    """Restart adb, refresh the forward, wake the tablet, ask the app to start its server, start Linux."""
    adb = adb or adb_mod.Adb()
    link_factory = link_factory or (lambda serial: link.usb_link(adb, serial, config.token()))
    say("Restarting the adb server...")
    adb.run("kill-server", timeout=15)
    sleep(1)
    adb.run("start-server", timeout=30)
    for serial in adb_mod.find_tablets(adb):
        say(f"Repairing {serial}...")
        adb.shell(serial, "input keyevent 82")                 # wake / dismiss the lock screen
        adb.shell(serial, UNPACK)                              # (re)start the app's runtime
        sleep(3)
        try:
            lk = link_factory(serial)                          # re-creates the forward
            if (lk.status().get("linux") or {}).get("installed"):
                lk.action("linux", op="start")
        except link.LinkError as exc:
            say(f"  {exc}")
    say("Repairs done; checking again.")


def main_doctor(args, adb=None):
    adb = adb or adb_mod.Adb()
    as_json = "--json" in args or "json" in args
    if "--fix" in args or "fix" in args:
        auto_fix(adb, say=(lambda text: None) if as_json else print)
    checks = run_checks(adb)
    print(to_json(checks) if as_json else format_text(checks))
    return 1 if summary(checks)["failed"] else 0
