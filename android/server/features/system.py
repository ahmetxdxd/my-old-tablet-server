"""Device-level actions: brightness, apps, power, charging, Wi-Fi, adb over network, clock, logs, speakers."""

import os
import re
import time

import bridge
import config
import root
from common import ActionError, bool_arg, choice_arg, int_arg, str_arg, tail

APP_PACKAGES = {"vlc": "org.videolan.vlc", "browser": "acr.browser.lightning",
                "terminal": "jackpal.androidterm", "bvnc": "com.iiordanov.freebVNC"}
BVNC_ACTIVITY = APP_PACKAGES["bvnc"] + "/com.iiordanov.bVNC.RemoteCanvasActivity"
VNC_URL_RE = re.compile(r"^vnc://[A-Za-z0-9.\-]{1,253}(:\d{1,5})?(/[^\s]*)?(\?[^\s]*)?$")
BATTERY_DIR = "/sys/class/power_supply/battery"
WPA_CONF = "/data/misc/wifi/wpa_supplicant.conf"
ADB_TCP_PORT = 5555
ZONE_RE = re.compile(r"^[A-Za-z0-9_+\-/]{1,64}$")
SSID_RE = re.compile(r"^[^\x00-\x1f\x7f\"\\]{1,32}$")
PSK_RE = re.compile(r"^[\x20\x21\x23-\x5b\x5d-\x7e]{8,63}$")   # printable ASCII without " and \
LOG_LINES = 120


def brightness(body):
    ok, text = bridge.send("brightness", str(int_arg(body, "level", 0, 255)))
    return ok, text or "Brightness set."


def _open_vnc_viewer(url):
    """The PC's Wi-Fi second screen: bVNC opened straight on the PC's vnc:// address."""
    if not VNC_URL_RE.match(url):
        raise ActionError("url must be a vnc:// address")
    ok, text = bridge.send("view", f"{BVNC_ACTIVITY} {url}")
    return ok, "Second screen viewer opened." if ok else text


def app(body):
    name = choice_arg(body, "app", set(APP_PACKAGES) | {"anime"})
    if name == "anime":
        from features import media
        return media.open_anime()
    if name == "bvnc" and body.get("url"):
        return _open_vnc_viewer(str_arg(body, "url", 500))
    ok, text = bridge.send("launch", APP_PACKAGES[name])
    return ok, text or f"Opening {name}."


def open_panel(_body):
    ok, text = bridge.send("panel")
    return ok, text or "Panel opened."


def reboot(_body):
    root.run("reboot", 10)
    return True, "Rebooting."


# -- charging ----------------------------------------------------------------------------
def charging(body):
    """Pause or resume charging through whichever sysfs switch this battery has."""
    enable = bool_arg(body, "enable")
    value, store_mode = ("1", "0") if enable else ("0", "1")
    script = "\n".join([
        f"[ -f {BATTERY_DIR}/charging_enabled ] && echo {value} > {BATTERY_DIR}/charging_enabled",
        f"[ -f {BATTERY_DIR}/store_mode ] && echo {store_mode} > {BATTERY_DIR}/store_mode",
        f"[ -f {BATTERY_DIR}/batt_slate_mode ] && echo {store_mode} > {BATTERY_DIR}/batt_slate_mode",
        f"ls {BATTERY_DIR}/charging_enabled {BATTERY_DIR}/store_mode {BATTERY_DIR}/batt_slate_mode 2>/dev/null",
    ])
    _ok, out = root.run(script, 15)
    if not out.strip():
        return False, "This battery has no charging switch."
    return True, "Charging resumed." if enable else "Charging paused."


# -- Wi-Fi -------------------------------------------------------------------------------
def wpa_block(ssid, psk, security):
    if security == "WPA-PSK":
        return f'network={{\n\tssid="{ssid}"\n\tpsk="{psk}"\n\tkey_mgmt=WPA-PSK\n\tpriority=10\n}}'
    return f'network={{\n\tssid="{ssid}"\n\tkey_mgmt=NONE\n\tpriority=10\n}}'


def merge_network(conf, ssid, psk, security):
    """Replaces the network block for ssid, or appends one (the proven logic of the old sync-wifi)."""
    block = wpa_block(ssid, psk, security)
    pattern = re.compile(r'network=\{[^{}]*?ssid="' + re.escape(ssid) + r'"[^{}]*?\}', re.DOTALL)
    if pattern.search(conf):
        return pattern.sub(lambda _m: block, conf)
    return conf.strip() + "\n\n" + block + "\n"


def current_ssid():
    ok, out = root.run("dumpsys wifi | grep 'state: CONNECTED'", 15)
    found = re.search(r'extra: "([^"]*)"', out) if ok else None
    return found.group(1) if found else None


def wifi_sync(body):
    ssid = str_arg(body, "ssid", 32)
    security = choice_arg({"security": body.get("security", "WPA-PSK")}, "security", {"WPA-PSK", "NONE"})
    psk = str_arg(body, "psk", 63, required=False)
    if not SSID_RE.match(ssid):
        raise ActionError("that network name has characters that cannot be stored")
    if security == "WPA-PSK" and not PSK_RE.match(psk):
        raise ActionError("the Wi-Fi password must be 8 to 63 printable characters without quotes or backslashes")
    root.require()
    if current_ssid() == ssid:
        return True, f"Already connected to {ssid}."
    ok, conf = root.run(["cat", WPA_CONF], 15)
    if not ok or not conf:
        raise ActionError("Could not read the tablet's Wi-Fi settings.")
    staged = os.path.join(config.private_dir(), "wpa_supplicant.conf")
    fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(merge_network(conf, ssid, psk, security) + "\n")
    try:
        ok, out = root.run([
            "sh", "-c", f"cp {staged} {WPA_CONF} && chown wifi:wifi {WPA_CONF} && chmod 660 {WPA_CONF} "
                        "&& svc wifi disable && sleep 1 && svc wifi enable"], 60)
    finally:
        os.remove(staged)
    if not ok:
        raise ActionError("Could not apply the Wi-Fi settings: " + tail(out, 200))
    time.sleep(4)
    _ok, ip = bridge.send("wifi-ip")
    return True, f"Wi-Fi network {ssid} saved." + (f" Tablet address: {ip.strip()}" if ip.strip() else ""), {"ip": ip.strip()}


# -- adb, clock --------------------------------------------------------------------------
def adb_tcp(body):
    enable = bool_arg(body, "enable")
    port = ADB_TCP_PORT if enable else -1
    # Detached: restarting adbd also ends the connection that asked for it
    root.run(f"setprop service.adb.tcp.port {port}; (sleep 1; stop adbd; start adbd) </dev/null >/dev/null 2>&1 &", 15)
    return True, f"adb over Wi-Fi is on (port {ADB_TCP_PORT})." if enable else "adb over Wi-Fi is off."


def set_clock(body):
    """Sets Android's clock (and the hardware RTC through Android's own date) and time zone."""
    epoch = int_arg(body, "epoch", 1_000_000_000, 4_000_000_000)
    zone = str_arg(body, "zone", 64)
    if not ZONE_RE.match(zone):
        raise ActionError("zone must look like Europe/Istanbul")
    stamp = time.strftime("%Y%m%d.%H%M%S", time.gmtime(epoch))
    script = (f"service call alarm 3 s16 {zone}\n"                    # IAlarmManager.setTimeZone
              f"TZ=UTC /system/bin/date -s {stamp}\n"                  # Android's date also writes the RTC
              "settings put global auto_time 1")
    ok, out = root.run(script, 30)
    synced = abs(time.time() - epoch) < 60
    return ok and synced, "Clock set." if ok and synced else "Clock could not be set. " + tail(out, 150)


# -- logs, speakers ----------------------------------------------------------------------
def logs(_body):
    path = os.path.join(config.DROP_DIR, "panel.log")
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()[-LOG_LINES:]
    except OSError:
        return True, "No log yet."
    text = tail("".join(lines), 8000)
    return True, text or "The log is empty.", {"path": path}


def speakers(body):
    op = choice_arg(body, "op", {"open", "close"})
    ok, text = bridge.send("speakers", op)
    if not ok:
        return False, text
    if op == "close":
        return True, "Speakers are loopback-only again."
    return True, "Speakers are open to the LAN.", {"key": text.strip(), "port": 4711}
