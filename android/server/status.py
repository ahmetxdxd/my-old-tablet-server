"""What the tablet reports about itself: the answer of /api/tablet and the base of the remote status."""

import glob
import os
import time

import bridge
import root
from common import local_ip, port_open, read_file

BATTERY_STATUS = {"2": "Charging", "3": "Discharging", "4": "Not charging", "5": "Full"}
PCM_PORT = 4711


def backlight_paths():
    for node in sorted(glob.glob("/sys/class/backlight/*")):
        if os.path.exists(node + "/brightness"):
            return node + "/brightness", node + "/max_brightness"
    return None, None


def android_model():
    """Readable device name from Android's build.prop."""
    props = {}
    for line in read_file("/system/build.prop").split("\n"):
        key, _, value = line.partition("=")
        props[key.strip()] = value.strip()
    name = f"{props.get('ro.product.manufacturer', '').capitalize()} {props.get('ro.product.model', '')}".strip()
    if name:
        return name
    ok, text = bridge.send("model")
    return text.strip() if ok and text.strip() else "Tablet"


def _memory():
    mem = {}
    for line in read_file("/proc/meminfo").split("\n"):
        key, _, rest = line.partition(":")
        if rest:
            mem[key] = int(rest.split()[0]) * 1024
    total = mem.get("MemTotal", 0)
    avail = mem.get("MemAvailable", mem.get("MemFree", 0) + mem.get("Cached", 0))
    return {"total": total, "used": total - avail}


def low_memory():
    """Under 1 GB: the panel starts in lite mode (a "1 GB" tablet reports a little less, so the line is at 900 MB)."""
    return 0 < _memory()["total"] < 900 * 1024 * 1024


def _battery():
    """(percent, status text, temperature in C) from the app, falling back to sysfs."""
    percent, status, temp = None, "", None
    ok, text = bridge.send("battery")
    parts = text.split() if ok else []
    if len(parts) == 3 and all(p.lstrip("-").isdigit() for p in parts):
        percent = int(parts[0])
        status = BATTERY_STATUS.get(parts[2], "")
        temp = int(parts[1]) / 10.0 if int(parts[1]) >= 0 else None
    base = "/sys/class/power_supply/battery/"
    if percent is None and read_file(base + "capacity").isdigit():
        percent, status = int(read_file(base + "capacity")), read_file(base + "status")
    raw_temp = read_file(base + "temp")
    if temp is None and raw_temp.lstrip("-").isdigit():
        temp = int(raw_temp) / 10.0
    return percent, status, temp


def _brightness():
    ok, text = bridge.send("get-brightness")
    if ok and text.strip().isdigit():
        return int(text), 255
    path, max_path = backlight_paths()
    value = read_file(path) if path else ""
    return (int(value) if value.isdigit() else None), int(read_file(max_path, "255") or 255) if max_path else 255


def _disk():
    for mount in ("/data", "/"):
        try:
            st = os.statvfs(mount)
            return {"total": st.f_blocks * st.f_frsize, "used": (st.f_blocks - st.f_bfree) * st.f_frsize}
        except OSError:
            continue
    return None


def tablet_status():
    percent, status, temp = _battery()
    bright, bright_max = _brightness()
    freq = read_file("/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq")
    loadavg = read_file("/proc/loadavg")
    return {
        "model": android_model(),
        "kernel": os.uname().release,
        "uptime": int(float(read_file("/proc/uptime", "0").split()[0])),
        "load": [float(x) for x in loadavg.split()[:3]] if loadavg else [],
        "memory": _memory(),
        "temp_c": round(temp, 1) if temp is not None else None,
        "cpu_mhz": int(freq) // 1000 if freq.isdigit() else None,
        "battery": {"percent": percent, "status": status},
        "brightness": {"value": bright, "max": bright_max},
        "disk": _disk(),
        "ip": local_ip(),
        "audio_bridge": port_open("127.0.0.1", PCM_PORT),
        "time": time.time(),
    }


def set_backlight(value):
    """Root only: writes every backlight node (a dark backlight over a live touch screen is the old 'screen off')."""
    value = int(value)
    return root.run("for f in /sys/class/backlight/*/brightness; do echo %d > \"$f\"; done" % value, 10)
