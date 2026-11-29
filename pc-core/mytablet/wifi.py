"""Mirror this PC's Wi-Fi network (SSID + key) to the tablet over the signed link.

The key goes only through `link` (never into a file) and only over USB: the Wi-Fi link is plain HTTP.
Linux: NetworkManager (`nmcli`). Windows: `netsh wlan`.
"""

import re
import shutil
import subprocess
from collections import namedtuple

from . import compat
from . import link

Network = namedtuple("Network", "ssid psk security")


def _run(argv, timeout=10):
    try:
        done = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **compat.TEXT, timeout=timeout,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout if done.returncode == 0 else ""


def _split_nmcli(line):
    """nmcli -t escapes ':' inside values as '\\:'."""
    parts, current, escaped = [], "", False
    for char in line:
        if escaped:
            current += char
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == ":":
            parts.append(current)
            current = ""
        else:
            current += char
    parts.append(current)
    return parts


def parse_nmcli_active(text):
    """Name of the first active Wi-Fi connection from `nmcli -t -f active,type,name connection show --active`."""
    for line in text.splitlines():
        parts = _split_nmcli(line)
        if len(parts) >= 3 and parts[0] == "yes" and parts[1] == "802-11-wireless":
            return ":".join(parts[2:])
    return None


def security_for(psk, key_mgmt=""):
    return "WPA-PSK" if (psk or key_mgmt == "wpa-psk") else "NONE"


def _nmcli_network():
    if not shutil.which("nmcli"):
        return None
    name = parse_nmcli_active(_run(["nmcli", "-t", "-f", "active,type,name", "connection", "show", "--active"]))
    if not name:
        return None
    value = lambda field: _run(["nmcli", "-s", "-g", field, "connection", "show", name]).strip()  # noqa: E731
    ssid = value("802-11-wireless.ssid") or name
    psk = value("802-11-wireless-security.psk")
    return Network(ssid, psk, security_for(psk, value("802-11-wireless-security.key-mgmt")))


def parse_netsh_ssid(text):
    for line in text.splitlines():
        match = re.match(r"^\s*SSID\s*:\s*(.+?)\s*$", line)
        if match:
            return match.group(1)
    return None


def parse_netsh_profile(text):
    key = re.search(r"Key Content\s*:\s*(.+?)\s*$", text, re.MULTILINE)
    return key.group(1) if key else ""


def _netsh_network():
    if not shutil.which("netsh"):
        return None
    ssid = parse_netsh_ssid(_run(["netsh", "wlan", "show", "interfaces"]))
    if not ssid:
        return None
    psk = parse_netsh_profile(_run(["netsh", "wlan", "show", "profile", f"name={ssid}", "key=clear"]))
    return Network(ssid, psk, security_for(psk))


def current_network():
    """The Wi-Fi network this PC is on, or None (Ethernet, offline, unsupported platform)."""
    return _nmcli_network() or _netsh_network()


def sync(lk, network=None):
    """Send the network to the tablet. Returns a short human message."""
    network = network or current_network()
    if not network:
        return "This PC is not on Wi-Fi: nothing to sync."
    if lk.kind != "usb":
        return "Wi-Fi credentials are only sent over USB (the Wi-Fi link is not encrypted)."
    if not lk.status().get("root"):
        return "Wi-Fi sync needs a rooted tablet; skipped."
    result = lk.action("wifi_sync", ssid=network.ssid, psk=network.psk, security=network.security)
    return (f"Synced Wi-Fi '{network.ssid}' to the tablet." if result.get("success")
            else f"Wi-Fi sync failed: {result.get('message')}")


def main_wifi(args):
    action = args[0] if args else "sync"
    if action != "sync":
        print("Usage: tablet wifi sync", flush=True)
        return 2
    print(sync(link.current()))
    return 0
