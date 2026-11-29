"""Second screen: the tablet as an extra monitor (Linux, KDE Plasma / Wayland).

krfb-virtualmonitor makes a virtual output in KWin, kscreen-doctor places it next to the real
one, and the bVNC viewer app on the tablet shows it. Geometry comes from the real primary output
and the tablet's real resolution; stopping restores the layout that was saved before.
"""

import re
import shutil
import subprocess
import sys
import time
from collections import namedtuple

from . import compat
from . import adb as adb_mod
from . import config, devices, link, paths, store

VNC_PORT = 5900
UNIT = "tablet-screen"
OUTPUT_NAME = "TabletScreen"
VIRTUAL_OUTPUT = "Virtual-" + OUTPUT_NAME
BVNC_PACKAGE = "com.iiordanov.freebVNC"
BVNC_ACTIVITY = BVNC_PACKAGE + "/com.iiordanov.bVNC.RemoteCanvasActivity"
DEFAULT_SIZE = (800, 480)
POSITIONS = ("left", "right", "top", "bottom")
POSITION_ALIASES = {"above": "top", "below": "bottom"}
CREATE_WAIT_ATTEMPTS = 20
LAYOUT_FILE = "screen_layout.json"

Output = namedtuple("Output", "name x y width height enabled priority")
ANSI = re.compile(r"\x1b\[[0-9;]*m")


class ScreenError(Exception):
    pass


# --- pure geometry (unit tested) ---------------------------------------------------------------------
def normalise_position(position):
    position = POSITION_ALIASES.get(position or "right", position or "right")
    if position not in POSITIONS:
        raise ScreenError(f"Position must be one of: {', '.join(POSITIONS)} (or above / below).")
    return position


def parse_outputs(text):
    """Outputs from `kscreen-doctor -o` (both the Plasma 5 and the one-line Plasma 6 layout)."""
    outputs = []
    for block in re.split(r"(?=Output:\s+\d+\s)", ANSI.sub("", text)):
        head = re.match(r"Output:\s+\d+\s+(\S+)", block)
        geometry = re.search(r"Geometry:\s*(-?\d+),(-?\d+)\s+(\d+)x(\d+)", block)
        if not head or not geometry:
            continue
        priority = re.search(r"priority\s+(\d+)", block)
        outputs.append(Output(head.group(1), *(int(g) for g in geometry.groups()),
                              enabled=bool(re.search(r"\benabled\b", block)),
                              priority=int(priority.group(1)) if priority else None))
    return outputs


def pick_primary(outputs):
    real = [o for o in outputs if o.enabled and not o.name.startswith("Virtual-")]
    if not real:
        raise ScreenError("No real display found in kscreen-doctor's output.")
    return next((o for o in real if o.priority == 1), real[0])


def virtual_position(position, primary, width, height):
    """Top-left corner for the tablet's output next to `primary`."""
    position = normalise_position(position)
    return {"right": (primary.x + primary.width, primary.y),
            "left": (primary.x - width, primary.y),
            "top": (primary.x, primary.y - height),
            "bottom": (primary.x, primary.y + primary.height)}[position]


def landscape(size):
    return (max(size), min(size))


def parse_size(text):
    match = re.match(r"^(\d{3,5})x(\d{3,5})$", text or "")
    if not match:
        raise ScreenError("Size must look like 1280x800.")
    return int(match.group(1)), int(match.group(2))


def viewer_url(host, password):
    return f"vnc://{host}:{VNC_PORT}/?VncPassword={password}"


# --- system plumbing ------------------------------------------------------------------------------------
def _run(argv, timeout=15):
    try:
        done = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **compat.TEXT, timeout=timeout,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, str(exc)
    return done.returncode, done.stdout


def kscreen_outputs():
    return parse_outputs(_run(["kscreen-doctor", "-o"])[1])


def check_tools():
    missing = [t for t in ("krfb-virtualmonitor", "kscreen-doctor", "systemd-run") if not shutil.which(t)]
    if not sys.platform.startswith("linux") or missing:
        raise ScreenError("The second screen needs Linux with KDE Plasma (Wayland): "
                          + (f"missing {', '.join(missing)}." if missing else "this is not Linux.")
                          + " Windows is not supported for this feature.")


def _save_layout(outputs):
    config.save_json(LAYOUT_FILE, {o.name: [o.x, o.y] for o in outputs if not o.name.startswith("Virtual-")})


def _restore_layout():
    saved = config.load_json(LAYOUT_FILE, {})
    args = [f"output.{name}.position.{x},{y}" for name, (x, y) in saved.items() if re.match(r"^[A-Za-z0-9_.-]+$", name)]
    if args:
        _run(["kscreen-doctor"] + args)


def _wait_for_output():
    for _ in range(CREATE_WAIT_ATTEMPTS):
        if any(o.name == VIRTUAL_OUTPUT for o in kscreen_outputs()):
            return
        time.sleep(0.5)
    raise ScreenError("KWin did not create the virtual display. Check your Plasma Wayland session.")


def pc_address():
    return devices.local_address() or "127.0.0.1"


def _tablet_size(adb, serial, override):
    if override:
        return landscape(parse_size(override))
    info = adb.probe(serial) if serial else None
    return landscape(info.size) if info and info.size else DEFAULT_SIZE


# --- the viewer on the tablet ----------------------------------------------------------------------------
def ensure_viewer(adb, serial, say):
    if BVNC_PACKAGE in adb.packages(serial):
        return
    say("Installing the bVNC viewer on the tablet (from the store)...")
    store.install_apk(adb, serial, "bvnc", say=say)


def push_optimized_database(adb, serial):
    """8-bit colour, 1:1 scale, view-only: only possible with root (the app's private folder)."""
    if not adb.has_root(serial):
        return False
    adb.push(serial, paths.data_path("VncDatabase.optimized"), "/data/local/tmp/VncDatabase")
    listing = adb.shell(serial, f"su -c 'ls -ld /data/data/{BVNC_PACKAGE}'").out.split()
    owner = listing[1] if len(listing) > 1 and re.match(r"^[A-Za-z0-9_]+$", listing[1]) else ""
    target = f"/data/data/{BVNC_PACKAGE}/databases/VncDatabase"
    chown = f"chown {owner}:{owner} {target}; " if owner else ""
    adb.shell(serial, f"su -c 'cp /data/local/tmp/VncDatabase {target} && {chown}chmod 600 {target}; "
                      f"rm -f /data/local/tmp/VncDatabase'")
    return True


def launch_viewer(adb, lk, url, say):
    if lk.serial:
        adb.shell(lk.serial, f"am force-stop {BVNC_PACKAGE}; am start -n {BVNC_ACTIVITY} -d '{url}'")
        return True
    result = lk.action("app", app="bvnc", url=url)
    if result.get("success"):
        return True
    say("Could not start the viewer over Wi-Fi. Open bVNC on the tablet and connect to: " + url.split("?")[0])
    return False


# --- start / stop / status --------------------------------------------------------------------------------
def start(position="right", mode="auto", size=None, say=print, adb=None, target=None):
    adb = adb or adb_mod.Adb()
    position = normalise_position(position)
    check_tools()
    lk = link.connect(target, adb)
    use_usb = lk.kind == "usb" and mode in ("auto", "usb")
    if mode == "usb" and lk.kind != "usb":
        raise ScreenError("USB mode was requested but the tablet is not attached over USB.")
    width, height = _tablet_size(adb, lk.serial, size)
    stop(say=lambda text: None, adb=adb, quiet=True)
    outputs = kscreen_outputs()
    primary = pick_primary(outputs)
    _save_layout(outputs)
    password = config.vnc_password()
    say(f"Creating the virtual display ({width}x{height})...")
    rc, out = _run(["systemd-run", "--user", f"--unit={UNIT}", shutil.which("krfb-virtualmonitor"), "--name", OUTPUT_NAME,
                    "--resolution", f"{width}x{height}", "--port", str(VNC_PORT), "--password", password])
    if rc != 0:
        raise ScreenError("Could not start krfb-virtualmonitor: " + out.strip()[-200:])
    _wait_for_output()
    x, y = virtual_position(position, primary, width, height)
    _run(["kscreen-doctor", f"output.{VIRTUAL_OUTPUT}.enable", f"output.{VIRTUAL_OUTPUT}.position.{x},{y}"])
    say(f"Placed the tablet {position} of {primary.name} ({primary.width}x{primary.height}) at {x},{y}.")
    if lk.serial:
        ensure_viewer(adb, lk.serial, say)
        push_optimized_database(adb, lk.serial)
    if use_usb:
        adb.reverse(lk.serial, VNC_PORT)
        url = viewer_url("127.0.0.1", password)
    else:
        url = viewer_url(pc_address(), password)
        say(f"Wi-Fi mode: the tablet connects to {pc_address()}:{VNC_PORT}. If a firewall blocks it: allow tcp/{VNC_PORT} from your LAN.")
    launch_viewer(adb, lk, url, say)
    return f"Second screen on ({'USB' if use_usb else 'Wi-Fi'}, {position}). Stop it with: tablet second-screen stop"


def stop(say=print, adb=None, quiet=False):
    adb = adb or adb_mod.Adb()
    _run(["systemctl", "--user", "stop", UNIT])
    _run(["systemctl", "--user", "reset-failed", UNIT])
    if shutil.which("pkill"):
        _run(["pkill", "-x", "krfb-virtualmonitor"])
    if shutil.which("kscreen-doctor"):
        _restore_layout()
    if adb.available():
        for serial in adb_mod.find_tablets(adb):
            adb.remove_reverse(serial, VNC_PORT)
            adb.shell(serial, f"am force-stop {BVNC_PACKAGE}")
    if not quiet:
        say("Second screen closed; the display layout is back to what it was.")


def agent_stop():
    stop(say=lambda text: None)
    return True, "Second screen stopped."


def status():
    rc, _ = _run(["systemctl", "--user", "is-active", UNIT])
    if rc != 0:
        return "Second screen: off"
    lines = [o for o in kscreen_outputs() if o.name == VIRTUAL_OUTPUT]
    detail = f" at {lines[0].x},{lines[0].y} ({lines[0].width}x{lines[0].height})" if lines else ""
    return "Second screen: ACTIVE" + detail


def main_screen(args, adb=None):
    action = args[0] if args else "help"
    rest = args[1:]
    if action in ("start", "usb", "wifi"):
        position = "right"
        size = None
        it = iter(rest)
        for item in it:
            if item == "--size":
                size = next(it, None)
            else:
                position = item
        print(start(position, "auto" if action == "start" else action, size, adb=adb))
    elif action == "stop":
        stop(adb=adb)
    elif action == "status":
        print(status())
    else:
        print("Usage: tablet second-screen start|usb|wifi [left|right|top|bottom] [--size WxH] | stop | status")
        return 2 if action != "help" else 0
    return 0
