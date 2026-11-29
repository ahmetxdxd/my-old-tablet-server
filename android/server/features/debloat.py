"""The debloater: freezes the packages in sh/debloat_packages.txt and applies the power settings.

One list is used both ways: apply() freezes it, restore() re-enables exactly the same packages
(the uninstaller calls it). Needs root; on a tablet without root the PC does the same over adb
(pc-core/mytablet/debloat.py, `tablet debloat`).
"""

import os
import re
import subprocess
import threading
import time

import root
from common import ActionError, choice_arg

HERE = os.path.dirname(os.path.abspath(__file__))
PACKAGE_FILE = os.path.join(HERE, "..", "sh", "debloat_packages.txt")
PACKAGE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z0-9_]+)+$")

# Disabling any of these makes Samsung KitKat's watchdog reboot the tablet or breaks it.
PROTECTED = frozenset({
    "com.android.systemui", "com.android.providers.downloads", "com.android.providers.media",
    "com.android.settings", "com.android.providers.telephony", "com.android.providers.contacts",
    "com.sec.android.provider.logsprovider", "com.sec.android.app.launcher", "com.sec.android.app.camera",
    "com.sec.android.app.myfiles",
    # system_server refuses to start without these
    "android", "com.android.location.fused", "com.android.providers.settings", "com.android.keyguard",
    "com.android.packageinstaller", "com.android.defcontainer", "com.android.shell", "com.android.externalstorage",
    "com.mytabletserver.panel",
})
# Switched back on after a freeze, in case an earlier run caught them
KEEP_ENABLED = ("com.sec.android.app.camera", "com.sec.android.app.myfiles",
                "com.sec.android.provider.logsprovider", "com.android.providers.contacts")
# Frozen only while the panel is the default home screen: without any home screen Android cannot start up properly
LAUNCHERS = frozenset({"com.android.launcher", "com.android.launcher2", "com.android.launcher3",
                       "com.google.android.launcher", "com.cyanogenmod.trebuchet"})
GROUP_RE = re.compile(r"^##\s*group\s+([a-z0-9_]+)\s+(on|off)\s*:\s*(.+)$")
APPLY_TIMEOUT = 300

# The speed and power choices (Debloat tool settings). The PC's adb debloater (pc-core/mytablet/debloat.py)
# reads the same values from the tablet, so both paths leave the tablet the same way.
ANIMATIONS = {"off": "0", "fast": "0.5", "normal": "1"}
TIMEOUTS = {"1 min": 60000, "5 min": 300000, "10 min": 600000, "30 min": 1800000}
DEFAULT_OPTIONS = {"animations": "fast", "stay_awake": True, "wifi_on": True, "fixed_brightness": True,
                   "screen_timeout": "10 min", "no_scan": False}
CLEAN_EVERY = {"off": 0, "15 min": 900, "30 min": 1800, "1 hour": 3600}


def groups(path=None):
    """[{id, title, default, packages}] in file order. Raises on a protected or malformed name."""
    out, current = [], None
    with open(path or PACKAGE_FILE, encoding="utf-8") as fh:
        for line in fh:
            match = GROUP_RE.match(line.strip())
            if match:
                current = {"id": match.group(1), "default": match.group(2) == "on", "title": match.group(3).strip(), "packages": []}
                out.append(current)
                continue
            name = line.split("#", 1)[0].strip()
            if not name:
                continue
            if not PACKAGE_RE.match(name):
                raise ActionError(f"bad package name in the debloat list: {name}")
            if name in PROTECTED:
                raise ActionError(f"{name} must never be debloated")
            if current is None:
                current = {"id": "other", "default": True, "title": "Other", "packages": []}
                out.append(current)
            if all(name not in g["packages"] for g in out):
                current["packages"].append(name)
    return out


def packages(path=None, chosen=None):
    """The package names in the list file: every group, or only the `chosen` group ids."""
    return [n for g in groups(path) if chosen is None or g["id"] in chosen for n in g["packages"]]


def options():
    """The owner's choices from the Debloat tool settings, with defaults for what was never set."""
    from config import load_config
    saved = load_config().get("tools", {}).get("debloat", {})
    out = dict(DEFAULT_OPTIONS)
    out.update({k: saved[k] for k in DEFAULT_OPTIONS if k in saved})
    chosen = saved.get("groups")
    out["groups"] = [g["id"] for g in groups() if (g["id"] in chosen if isinstance(chosen, list) else g["default"])]
    return out


def speed_settings(opts):
    """[(scope, key, value)] for the chosen animation speed, Wi-Fi, brightness and screen timeout."""
    out = []
    scale = ANIMATIONS.get(opts.get("animations"), "0.5")
    out += [("global", key, scale) for key in ("window_animation_scale", "transition_animation_scale", "animator_duration_scale")]
    if opts.get("wifi_on", True):
        out.append(("global", "wifi_sleep_policy", "2"))
    if opts.get("no_scan"):
        out += [("global", "wifi_scan_always_enabled", "0"), ("secure", "location_mode", "0"),
                ("secure", "location_providers_allowed", "-gps"), ("secure", "location_providers_allowed", "-network")]
    if opts.get("fixed_brightness", True):
        out.append(("system", "screen_brightness_mode", "0"))
    timeout = TIMEOUTS.get(opts.get("screen_timeout"))
    if timeout:
        out.append(("system", "screen_off_timeout", str(timeout)))
    return out


def speed_script(opts):
    lines = [f"settings put {scope} {key} {value} 2>/dev/null" for scope, key, value in speed_settings(opts)]
    lines.append(f"svc power stayon {'true' if opts.get('stay_awake', True) else 'false'} 2>/dev/null")
    return lines


def apply_script(names, opts=None):
    opts = opts or dict(DEFAULT_OPTIONS)
    lines = [
        'echo tablet_server_lock > /sys/power/wake_lock 2>/dev/null',   # keep the CPU awake with the screen off
        "svc wifi enable 2>/dev/null",
    ]
    lines += speed_script(opts)
    if names:
        lines.append("for pkg in %s; do" % " ".join(names))
        lines.append('  am force-stop "$pkg" >/dev/null 2>&1; pm disable "$pkg" >/dev/null 2>&1; pm block "$pkg" >/dev/null 2>&1')
        lines.append("done")
    lines += [f"pm enable {pkg} >/dev/null 2>&1; pm unblock {pkg} >/dev/null 2>&1" for pkg in KEEP_ENABLED]
    lines += ["pm clear com.sec.android.app.launcher >/dev/null 2>&1",   # drops empty Samsung folders
              "sync", "echo 3 > /proc/sys/vm/drop_caches 2>/dev/null", "echo DEBLOAT_OK"]
    return "\n".join(lines)


def kept():
    """Packages the owner never wants frozen (Debloat tool settings)."""
    from config import load_config
    text = load_config().get("tools", {}).get("debloat", {}).get("keep", "")
    return {line.strip() for line in str(text).splitlines() if PACKAGE_RE.match(line.strip())}


def _package_names(flag, as_root):
    command = f"pm list packages {flag} 2>/dev/null"
    if as_root:
        ok, out = root.run(command, 60)
    else:       # pm only lists packages, which any app may do
        try:
            out = subprocess.run(["sh", "-c", command], capture_output=True, text=True, timeout=60).stdout
            ok = True
        except (OSError, subprocess.SubprocessError):
            ok, out = False, ""
    if not ok:
        return set()
    return {line.split(":", 1)[1].strip() for line in out.splitlines() if line.startswith("package:")}


def frozen_count():
    """How many listed packages are frozen now: disabled, or hidden by `pm block` (the PC's adb debloater)."""
    as_root = root.available()
    hidden = _package_names("-u", as_root) - _package_names("", as_root)
    return len((hidden | _package_names("-d", as_root)) & set(packages()))


def apply(opts=None):
    """Freezes the chosen groups (minus the never-freeze list) and applies the speed settings. Needs root."""
    root.require()
    opts = opts or options()
    keep = kept()
    if not (home_state() or {}).get("default"):
        keep |= LAUNCHERS
    names = [n for n in packages(chosen=opts["groups"]) if n not in keep]
    ok, out = root.run(apply_script(names, opts), APPLY_TIMEOUT)
    done = ok and "DEBLOAT_OK" in out
    thaw = [n for n in packages() if n not in names]     # groups no longer chosen, and the never-freeze list
    if done and thaw:
        root.run(restore_script(thaw), APPLY_TIMEOUT)
    return done, (f"Froze {len(names)} unused packages ({len(opts['groups'])} groups) and applied the speed settings."
                  if done else "The debloater did not finish: " + out[-200:])


def speed(opts=None):
    """Only the speed and power settings, nothing frozen. Needs root (or the PC over adb)."""
    root.require()
    ok, out = root.run("\n".join(speed_script(opts or options()) + ["echo SPEED_OK"]), 60)
    done = ok and "SPEED_OK" in out
    return done, "Applied the speed settings." if done else "The settings did not apply: " + out[-200:]


def clean():
    """Stops apps running in the background and drops caches: frees memory now. Works without root."""
    if root.available():
        root.run("am kill-all 2>/dev/null; sync; echo 3 > /proc/sys/vm/drop_caches 2>/dev/null", 60)
    import bridge
    ok, text = bridge.send("trim", "", timeout=60)
    if not ok:
        return False, text or "Could not stop the background apps."
    return True, text or "Stopped the apps running in the background."


def home_state():
    """{enabled, default, others} of the panel as Android's home screen; None when the app does not answer."""
    import bridge
    ok, text = bridge.send("home-app", "status")
    parts = text.split() if ok else []
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        return None
    return {"enabled": parts[0] == "1", "default": parts[1] == "1", "others": int(parts[2])}


def home_app(body):
    """Makes the panel Android's home screen, or gives that back to the tablet's own launcher."""
    import bridge
    op = choice_arg({"op": body.get("op", "status")}, "op", {"on", "off", "status"})
    if op != "status":
        ok, text = bridge.send("home-app", op)
        if not ok:
            return False, text or "The app refused."
    state = home_state()
    if state is None:
        return False, "The Android app is too old or not reachable: run on the PC: tablet install"
    if op == "on" and not state["default"]:
        text = "Android is asking which home screen to use: pick My Tablet Server and Always."
    elif state["default"]:
        text = "The panel is the home screen."
    elif state["enabled"]:
        text = "The panel can be the home screen, but another one is the default."
    else:
        text = "The tablet's own launcher is the home screen."
    return True, text, state


def apps_list(_body):
    """Every app with an icon on the tablet: the panel's own app drawer."""
    import bridge
    from urllib.parse import unquote_plus
    ok, text = bridge.send("apps")
    if not ok:
        return False, text
    found = []
    for word in text.split():
        name, _, label = word.partition("=")
        if PACKAGE_RE.match(name):
            found.append({"package": name, "label": unquote_plus(label)[:60] or name})
    return True, f"{len(found)} apps.", {"apps": found}


def android_settings(_body):
    import bridge
    ok, text = bridge.send("android-settings")
    return ok, text or "Opened."


def clean_seconds():
    """How often the tablet stops its background apps by itself (0 = never)."""
    from config import load_config
    return CLEAN_EVERY.get(load_config().get("tools", {}).get("debloat", {}).get("auto_clean"), 0)


def auto_clean_loop(sleep=time.sleep, now=time.monotonic):
    last = now()
    while True:
        sleep(60)
        every = clean_seconds()
        if not every:
            last = now()
        elif now() - last >= every:
            last = now()
            try:
                clean()
            except Exception as exc:      # the next round tries again
                print(f"[debloat] automatic clean skipped: {exc}", flush=True)


def start_auto_clean():
    threading.Thread(target=auto_clean_loop, daemon=True, name="auto-clean").start()


def restore_script(names):
    return "\n".join([
        "installed=$(pm list packages -u 2>/dev/null)",   # -u: also the apps pm block hid
        "for pkg in %s; do" % " ".join(names),
        '  case "$installed" in *"package:$pkg"*)',
        '    pm enable "$pkg" >/dev/null 2>&1; pm unblock "$pkg" >/dev/null 2>&1; pm unhide "$pkg" >/dev/null 2>&1 ;;',
        "  esac", "done", "echo RESTORE_OK"])


def restore():
    root.require()
    names = packages()
    ok, out = root.run(restore_script(names), APPLY_TIMEOUT)
    done = ok and "RESTORE_OK" in out
    return done, (f"Re-enabled the {len(names)} packages the debloater froze." if done
                  else "Restoring did not finish: " + out[-200:])


def debloat(body):
    op = choice_arg({"op": body.get("op", "apply")}, "op", {"apply", "restore", "speed", "clean"})
    return {"apply": apply, "restore": restore, "speed": speed, "clean": clean}[op]()
