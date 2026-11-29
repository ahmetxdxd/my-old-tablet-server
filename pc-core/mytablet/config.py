"""Per-user settings: 0700 directory, 0600 files, pairing token, remembered tablets.

The location is read on every call (not at import) so tests and `TABLET_CONFIG_DIR` can redirect it.
The directory name is kept from the old scripts so existing installs and habits survive.
"""

import json
import os
import re
import secrets
import tempfile

PRIVATE_DIR_MODE = 0o700
PRIVATE_FILE_MODE = 0o600
TOKEN_BYTES = 32
VNC_PASSWORD_LENGTH = 8

_runtime_device = None  # set by `-s <device>` for this process only


def config_dir():
    path = os.path.expanduser(os.environ.get("TABLET_CONFIG_DIR", "~/.config/my-tablet-server"))
    os.makedirs(path, mode=PRIVATE_DIR_MODE, exist_ok=True)
    _chmod(path, PRIVATE_DIR_MODE)
    return path


def _chmod(path, mode):
    try:
        os.chmod(path, mode)
    except OSError:
        pass  # Windows and some file systems have no POSIX modes


def path(name):
    return os.path.join(config_dir(), name)


def write_private(file_path, text):
    """Write a file that only this user can read (created 0600, never briefly wider)."""
    fd = os.open(file_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, PRIVATE_FILE_MODE)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    _chmod(file_path, PRIVATE_FILE_MODE)


def read_text(name, default=""):
    try:
        with open(path(name), encoding="utf-8") as handle:
            return handle.read().strip()
    except OSError:
        return default


def private_temp_dir():
    """A fresh 0700 directory for files that carry secrets; the caller removes it."""
    return tempfile.mkdtemp(prefix="mytablet-")  # mkdtemp creates it 0700


def load_json(name, default):
    try:
        with open(path(name), encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, type(default)) else default
    except (OSError, ValueError):
        return default


def save_json(name, data):
    write_private(path(name), json.dumps(data, indent=2) + "\n")


# --- pairing token (shared with the tablet and the PC agent) ------------------------------
def token_file():
    return path("agent_token")


def token(create=True):
    value = read_text("agent_token")
    if value or not create:
        return value or None
    return rotate_token()


def rotate_token():
    value = secrets.token_hex(TOKEN_BYTES)
    write_private(token_file(), value + "\n")
    return value


# --- agent settings ---------------------------------------------------------------------------
def agent_settings():
    return load_json("agent.json", {})


def set_agent_setting(key, value):
    settings = agent_settings()
    settings[key] = value
    save_json("agent.json", settings)


def service_settings():
    return {"battery_guard": True, "wifi_sync": True, **load_json("service.json", {})}


def set_service_setting(key, value):
    settings = load_json("service.json", {})
    settings[key] = value
    save_json("service.json", settings)


# --- selected / remembered tablets -------------------------------------------------------------
def set_runtime_device(device):
    global _runtime_device
    _runtime_device = device or None


def active_device():
    return read_text("active_device").replace("\r", "")


def set_active_device(device_id):
    write_private(path("active_device"), device_id + "\n")


def selected_device():
    """-s option, then TABLET_DEVICE, then ANDROID_SERIAL, then the active-device file."""
    return (_runtime_device or os.environ.get("TABLET_DEVICE") or os.environ.get("ANDROID_SERIAL")
            or active_device() or None)


IP_RE = re.compile(r"^\d{1,3}(\.\d{1,3}){3}$")


def known_tablets():
    """Wi-Fi addresses (one per line) remembered from `devices connect`, scans and USB sightings."""
    ips = [line.strip() for line in read_text("known_tablets.txt").splitlines()]
    remembered = [entry.get("wifi_ip") for entry in load_json("tablets.json", {}).values()]
    seen, result = set(), []
    for ip in ips + remembered:
        if ip and IP_RE.match(ip) and ip not in seen:
            seen.add(ip)
            result.append(ip)
    return result


def remember_tablet_ip(ip, serial=None):
    if not ip or not IP_RE.match(ip):
        return
    if serial:
        db = load_json("tablets.json", {})
        old = (db.get(serial) or {}).get("wifi_ip")
        db[serial] = {"wifi_ip": ip}
        save_json("tablets.json", db)
        if old and old != ip and active_device() == "wifi:" + old:
            set_active_device("wifi:" + ip)  # the selected Wi-Fi tablet follows its new address
    ips = [line.strip() for line in read_text("known_tablets.txt").splitlines() if line.strip()]
    if ip not in ips:
        write_private(path("known_tablets.txt"), "\n".join(ips + [ip]) + "\n")


def vnc_password():
    """Each PC makes its own on first use; a password in a public repository protects nothing."""
    value = read_text("vnc_password")
    if not value:
        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"
        value = "".join(secrets.choice(alphabet) for _ in range(VNC_PASSWORD_LENGTH))
        write_private(path("vnc_password"), value + "\n")
    return value
