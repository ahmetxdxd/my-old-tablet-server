"""Device listing, selection and discovery (USB, adb-over-Wi-Fi and tablets found on the LAN)."""

import ipaddress
import json
import re
import socket
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

from . import compat
from . import adb as adb_mod
from . import config, link

SCAN_WORKERS = 64
SWEEP_TIMEOUT = 0.4
ADB_TCP_PORT = 5555


def _is_network_serial(serial):
    return bool(re.match(r"^\d{1,3}(\.\d{1,3}){3}:\d+$", serial))


def _usb_entry(adb, device, active):
    entry = {"id": device.serial, "type": "wifi" if _is_network_serial(device.serial) else "usb",
             "state": device.state, "model": "unknown", "android": "?", "battery": None,
             "battery_status": "?", "temp": None, "root": False, "ip": "", "ours": False,
             "app_version": "", "linux": False}
    if device.state == "device":
        info = adb.probe(device.serial)
        entry.update(model=info.model, android=info.android, battery=info.battery,
                     battery_status=info.battery_status, temp=info.temp_c, root=info.root, ip=info.ip,
                     ours=info.linux or info.app, app_version=info.app_version, linux=info.linux)
        if info.ip and (info.linux or info.app):
            config.remember_tablet_ip(info.ip, device.serial)
    elif _is_network_serial(device.serial):
        entry["ip"] = device.serial.split(":")[0]
    entry["active"] = bool(active) and (device.serial == active or (bool(entry["ip"]) and active in (entry["ip"], "wifi:" + entry["ip"])))
    return entry


def _wifi_entry(ip, token, active):
    lk = link.wifi_link(ip, token)
    ping = lk.ping()
    if not ping or ping.get("id") not in (link.own_fingerprint(token), None):
        return None  # silent, or something else that took over the address
    entry = {"id": "wifi:" + ip, "type": "wifi", "state": "online", "model": ping.get("model") or "Tablet",
             "android": "?", "battery": None, "battery_status": "?", "temp": None, "root": False, "ip": ip,
             "ours": True, "app_version": "", "linux": False}
    try:
        status = lk.status()
        battery = status.get("battery") or {}
        entry.update(battery=battery.get("percent"), battery_status=battery.get("status") or "?",
                     temp=status.get("temp_c"), root=bool(status.get("root")),
                     linux=bool((status.get("linux") or {}).get("installed")),
                     app_version=str(status.get("app_version") or ""))
    except link.LinkError:
        pass
    entry["active"] = bool(active) and active in (entry["id"], ip)
    return entry


def scan(adb=None, wifi=True):
    """Every device we can see: one combined adb call per device, one HTTP ping per known address."""
    adb = adb or adb_mod.Adb()
    active = config.selected_device() or ""
    devices = adb.devices() if adb.available() else []
    with ThreadPoolExecutor(max_workers=8) as pool:
        entries = list(pool.map(lambda d: _usb_entry(adb, d, active), devices))
    if wifi:
        covered = {e["ip"] for e in entries if e["ip"]}
        token = config.token()
        todo = [ip for ip in config.known_tablets() if ip not in covered]
        with ThreadPoolExecutor(max_workers=8) as pool:
            entries += [e for e in pool.map(lambda ip: _wifi_entry(ip, token, active), todo) if e]
    _ensure_active(adb, entries)
    return entries


def _ensure_active(adb, entries):
    """No selection yet: select the tablet by the ownership rule (never the first device)."""
    if any(e["active"] for e in entries):
        return
    ours = [e for e in entries if e["ours"] and e["state"] in ("device", "online")]
    linux_first = sorted(ours, key=lambda e: not e["linux"])
    if linux_first:
        config.set_active_device(linux_first[0]["id"])
        linux_first[0]["active"] = True


def set_active(device_id):
    if not re.match(r"^(wifi:)?[A-Za-z0-9._:-]{1,64}$", device_id or ""):
        raise ValueError("Invalid device id")
    config.set_active_device(device_id)
    return f"Active tablet set to {device_id}"


def connect_wifi(ip, port=ADB_TCP_PORT, adb=None):
    """Remember a Wi-Fi tablet; also `adb connect` it when adb-over-network is on."""
    try:
        ip = str(ipaddress.ip_address(str(ip).strip()))
    except ValueError:
        raise ValueError("A valid IP address is required")
    port = int(port)
    if not 1 <= port <= 65535:
        raise ValueError("Port must be between 1 and 65535")
    config.remember_tablet_ip(ip)
    adb = adb or adb_mod.Adb()
    notes = []
    if adb.available():
        result = adb.run("connect", f"{ip}:{port}", timeout=15)
        notes.append((result.out or result.err).strip() or "adb connect gave no answer")
    ping = link.wifi_link(ip, config.token()).ping()
    notes.append("The tablet server answers on Wi-Fi." if ping else "The tablet server does not answer on Wi-Fi yet (it may be asleep).")
    return f"Saved {ip}. " + " ".join(notes)


# --- LAN discovery ---------------------------------------------------------------------------------
def neighbour_addresses():
    """IPv4 addresses from the ARP / neighbour table (Linux /proc, `arp -a` elsewhere)."""
    found = []
    try:
        with open("/proc/net/arp", encoding="utf-8") as handle:
            found = [line.split()[0] for line in handle.read().splitlines()[1:] if line.split()]
    except OSError:
        try:
            out = subprocess.run(["arp", "-a"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **compat.TEXT, timeout=5,
                                 stdin=subprocess.DEVNULL).stdout
            found = re.findall(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b", out)
        except (OSError, subprocess.TimeoutExpired):
            pass
    return [ip for ip in found if config.IP_RE.match(ip)]


def local_address(towards="1.1.1.1"):
    """This PC's address on the route towards `towards` (no packet is sent)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect((towards, 9))
            return probe.getsockname()[0]
        except OSError:
            return ""


def sweep_candidates():
    own = local_address()
    if not own:
        return []
    network = ipaddress.ip_network(own + "/24", strict=False)
    return [str(h) for h in network.hosts() if str(h) != own]


def _answers_as_tablet(ip):
    return ip if link.wifi_link(ip, config.token()).ping() else None


def scan_network(sweep=True):
    """Probe known + neighbour (+ the whole /24) addresses on the tablet server port; remember hits."""
    candidates = list(dict.fromkeys(config.known_tablets() + neighbour_addresses() + (sweep_candidates() if sweep else [])))
    gateway_free = [ip for ip in candidates if not ip.endswith(".255") and not ip.startswith("127.")]
    with ThreadPoolExecutor(max_workers=SCAN_WORKERS) as pool:
        hits = [ip for ip in pool.map(_quick_probe, gateway_free) if ip]
    for ip in hits:
        config.remember_tablet_ip(ip)
    return hits


def _quick_probe(ip):
    try:
        with socket.create_connection((ip, adb_mod.TABLET_PORT), timeout=SWEEP_TIMEOUT):
            pass
    except OSError:
        return None
    return _answers_as_tablet(ip)


# --- output ------------------------------------------------------------------------------------------
def format_table(entries):
    if not entries:
        return "No tablets detected.\nConnect one with USB, or: tablet devices connect <IP>   (or: tablet devices scan)"
    rows = [("", "DEVICE", "TYPE", "MODEL", "BATTERY", "TEMP", "ROOT", "IP", "STATE")]
    for e in entries:
        rows.append(("*" if e["active"] else "", e["id"], e["type"], e["model"] + ("" if e["ours"] else " (not set up)"),
                     f"{e['battery']}%" if e["battery"] is not None else "?",
                     f"{e['temp']:.0f}C" if e["temp"] is not None else "?", "yes" if e["root"] else "no",
                     e["ip"] or "-", e["state"]))
    widths = [max(len(str(r[i])) for r in rows) for i in range(len(rows[0]))]
    return "\n".join("  ".join(str(c).ljust(w) for c, w in zip(row, widths)).rstrip() for row in rows)


def main_devices(args):
    action = args[0] if args else "list"
    rest = args[1:]
    if action in ("json", "--json"):
        print(json.dumps(scan()))
    elif action in ("list", "--list", ""):
        print(format_table(scan()))
    elif action in ("get-active", "--get-active"):
        print(config.selected_device() or "")
    elif action in ("set-active", "--set-active"):
        if not rest:
            print("Usage: tablet devices set-active <device_id>", file=sys.stderr)
            return 2
        print(set_active(rest[0]))
    elif action in ("connect", "add"):
        if not rest:
            print("Usage: tablet devices connect <TABLET_IP> [PORT]", file=sys.stderr)
            return 2
        print(connect_wifi(rest[0], rest[1] if len(rest) > 1 else ADB_TCP_PORT))
    elif action in ("scan", "discover"):
        hits = scan_network()
        print(f"Found {len(hits)} tablet(s) on the network: {', '.join(hits) or 'none'}")
        print(format_table(scan()))
    else:
        print(f"Unknown devices command: {action}. Try: list | json | set-active <id> | connect <ip> | scan", file=sys.stderr)
        return 2
    return 0
