"""The single control channel to a tablet: signed HTTP to the tablet server (Contract B).

USB: through `adb forward tcp:<free local port> tcp:5057`. Wi-Fi: straight to the tablet.
USB is preferred whenever the tablet is attached; otherwise the remembered Wi-Fi address is used.
Every request carries the HMAC signature of `panel_auth`; the pairing token never travels.
"""

import json
import re
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from . import adb as adb_mod
from . import config, panel_auth

APP_ID = "my-tablet-server"
REQUEST_TIMEOUT = 15
PING_TIMEOUT = 1.5
JOB_POLL_SECONDS = 2
JOB_TIMEOUT_SECONDS = 900


class LinkError(Exception):
    """Something the user can act on; the message is short and says what to do."""


class Link:
    def __init__(self, base_url, kind, label, token, serial=None, ip=None):
        self.base_url = base_url.rstrip("/")
        self.kind = kind            # "usb" (adb forward) or "wifi"
        self.label = label
        self.token = token
        self.serial = serial        # adb serial, when adb is involved
        self.ip = ip
        self._clock_offset = 0.0

    # --- raw HTTP ---------------------------------------------------------------------------------
    def _send(self, method, path, body, signed, timeout):
        data = body if body else None
        headers = {"Content-Type": "application/json"} if body else {}
        if signed:
            headers.update(panel_auth.sign(self.token, method, path, body or b"", now=time.time() + self._clock_offset))
        request = urllib.request.Request(self.base_url + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.status, _decode(response.read())
        except urllib.error.HTTPError as exc:
            with exc:       # the error body is the tablet's message
                return exc.code, _decode(exc.read())
        except (urllib.error.URLError, OSError) as exc:
            raise LinkError(f"The tablet server does not answer ({self.label}). Is the app running? "
                            f"Try: tablet doctor --fix") from exc

    def request(self, method, path, payload=None, signed=True, timeout=REQUEST_TIMEOUT):
        body = json.dumps(payload).encode() if payload is not None else b""
        status, data = self._send(method, path, body, signed, timeout)
        if status == 401 and data.get("reason") == "clock skew":
            self._learn_clock_offset()
            status, data = self._send(method, path, body, signed, timeout)
        if status == 401:
            raise LinkError("The tablet does not accept this PC's pairing token. Re-pair with: tablet panel pair")
        if status == 429:
            raise LinkError("The tablet is rate-limiting this PC after failed attempts. Wait a minute.")
        if status in (403, 404):
            raise LinkError(f"The tablet refused the request ({status}); is it running an up-to-date app? Try: tablet update")
        return status, data

    def _learn_clock_offset(self):
        _, data = self._send("GET", "/api/ping", b"", False, PING_TIMEOUT * 2)
        if isinstance(data.get("time"), (int, float)):
            self._clock_offset = data["time"] - time.time()

    # --- the API ----------------------------------------------------------------------------------
    def ping(self):
        """Unauthenticated identity: {"app","version","id","model","time"} or None."""
        try:
            status, data = self._send("GET", "/api/ping", b"", False, PING_TIMEOUT)
        except LinkError:
            return None
        return data if status == 200 and data.get("app") == APP_ID else None

    def health(self):
        """/api/health answers loopback peers only, i.e. through the USB forward."""
        status, data = self._send("GET", "/api/health", b"", False, PING_TIMEOUT * 2)
        return data if status == 200 else None

    def status(self):
        status, data = self.request("GET", "/api/remote/status")
        if status != 200:
            raise LinkError(f"The tablet could not report its status ({status}).")
        return data

    def action(self, name, /, **args):
        """Run a remote action; returns {"success", "message", "data"?}. Never raises for a refusal."""
        status, data = self.request("POST", "/api/remote/action", dict(args, action=name), timeout=60)
        if not isinstance(data, dict) or "success" not in data:
            return {"success": False, "message": f"Unexpected answer from the tablet ({status})."}
        return data

    def action_or_raise(self, name, /, **args):
        result = self.action(name, **args)
        if not result.get("success"):
            raise LinkError(result.get("message") or f"{name} failed")
        return result

    def wait_job(self, progress=None, timeout=JOB_TIMEOUT_SECONDS, sleep=time.sleep):
        """Poll `store_job` until the background job ends. Returns its final message."""
        deadline = time.time() + timeout
        last = ""
        while time.time() < deadline:
            result = self.action("store_job")
            data = result.get("data") or {}
            message = data.get("message") or result.get("message", "")
            if progress and message and message != last:
                progress(message)
                last = message
            if not data.get("running"):
                if data.get("ok") is False:
                    raise LinkError(message or "The tablet job failed.")
                return message
            sleep(JOB_POLL_SECONDS)
        raise LinkError("The tablet is still busy after 15 minutes; check it with: tablet status")


def _decode(raw):
    try:
        data = json.loads(raw.decode("utf-8") or "{}")
        return data if isinstance(data, dict) else {}
    except (ValueError, UnicodeDecodeError):
        return {}


# --- choosing the transport -----------------------------------------------------------------------
_ADB_NETWORK_SERIAL = re.compile(r"^\d{1,3}(\.\d{1,3}){3}:\d+$")


def usb_link(adb, serial, token):
    port = adb.ensure_forward(serial, adb_mod.TABLET_PORT)
    kind = "wifi-adb" if _ADB_NETWORK_SERIAL.match(serial) else "usb"
    return Link(f"http://127.0.0.1:{port}", "usb", f"{kind} {serial}", token, serial=serial)


def wifi_link(ip, token):
    return Link(f"http://{ip}:{adb_mod.TABLET_PORT}", "wifi", f"Wi-Fi {ip}", token, ip=ip)


def own_fingerprint(token):
    return panel_auth.fingerprint(token)


def remembered_wifi_link(token, candidates=None):
    """First remembered address that answers /api/ping as a tablet paired with this PC."""
    ips = list(candidates if candidates is not None else config.known_tablets())
    if not ips:
        return None
    links = [wifi_link(ip, token) for ip in ips]
    with ThreadPoolExecutor(max_workers=min(16, len(links))) as pool:
        pings = list(pool.map(lambda lk: lk.ping(), links))
    fingerprint = own_fingerprint(token)
    for candidate, ping in zip(links, pings):
        if ping and ping.get("id") in (fingerprint, None):
            return candidate
    return None


def connect(target=None, adb=None):
    """Open a Link: explicit/selected USB serial, else the tablet rule, else remembered Wi-Fi."""
    adb = adb or adb_mod.Adb()
    token = config.token()
    target = target or config.selected_device()
    if target and target.startswith("wifi:"):
        ip = target[len("wifi:"):]
        if not config.IP_RE.match(ip):
            raise LinkError(f"Invalid Wi-Fi address: {ip}")
        return wifi_link(ip, token)
    serial = adb_mod.resolve_serial(adb, target) if adb.available() else None
    if serial:
        return usb_link(adb, serial, token)
    found = remembered_wifi_link(token)
    if found:
        return found
    if target:
        raise LinkError(f"Tablet {target} is not connected. Plug it in, or check: tablet devices")
    raise LinkError("No tablet found. Connect it with USB (and enable USB debugging) or put it on the same Wi-Fi. "
                    "See: tablet devices")


_current = {}


def current(target=None, adb=None, fresh=False):
    key = target or ""
    if fresh or key not in _current:
        _current[key] = connect(target, adb)
    return _current[key]


def remote_action(name, /, _link=None, **args):
    """The one entry point for everything that acts on the tablet (Contract B)."""
    return (_link or current()).action(name, **args)
