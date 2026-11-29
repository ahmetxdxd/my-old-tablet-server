"""The PC-facing API: /api/ping, /api/remote/status and /api/remote/action.

The PC proves it knows the pairing token with an HMAC signature (panel_auth); the token itself never
crosses the network. Peers must be on a private LAN (or loopback), and a peer that keeps failing
is locked out for a minute: the same pattern as the PC agent.
"""

import ipaddress
import threading
import time

import actions
import appstore
import bridge
import config
import linux
import panel_auth
import root
import status
from common import ActionError, ValidationError
from features import cctv, modes, screensaver

APP_ID = "my-tablet-server"
RATE_LIMIT = 8
RATE_WINDOW = 60

LAN_NETWORKS = [ipaddress.ip_network(n) for n in (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16",   # loopback, RFC 1918, link-local
    "::1/128", "fc00::/7", "fe80::/10",
)]


def _address(ip):
    try:
        addr = ipaddress.ip_address(ip.split("%")[0])
    except ValueError:
        return None
    return addr.ipv4_mapped if addr.version == 6 and addr.ipv4_mapped else addr


def client_allowed(ip):
    """Only LAN / loopback clients (explicit list: ipaddress.is_private also covers documentation ranges)."""
    addr = _address(ip)
    return addr is not None and any(addr in net for net in LAN_NETWORKS if net.version == addr.version)


def is_loopback(ip):
    addr = _address(ip)
    return addr is not None and addr.is_loopback


class RateLimiter:
    def __init__(self, limit=RATE_LIMIT, window=RATE_WINDOW):
        self.limit, self.window = limit, window
        self.fails = {}
        self.lock = threading.Lock()

    def blocked(self, ip):
        with self.lock:
            now = time.time()
            self.fails[ip] = [t for t in self.fails.get(ip, []) if now - t < self.window]
            return len(self.fails[ip]) >= self.limit

    def fail(self, ip):
        with self.lock:
            self.fails.setdefault(ip, []).append(time.time())


LIMITER = RateLimiter()
_verifiers = {}
_verifier_lock = threading.Lock()


def _verifier(token):
    """One verifier per token, so its replay memory survives between requests."""
    with _verifier_lock:
        if token not in _verifiers:
            _verifiers.clear()   # a re-paired token replaces the old one
            _verifiers[token] = panel_auth.Verifier(token)
        return _verifiers[token]


def authenticate(ip, method, path, body, headers):
    """Returns (http_status, error_payload) or (200, None) when the request may proceed."""
    if not client_allowed(ip):
        return 403, {"error": "forbidden"}
    if LIMITER.blocked(ip):
        return 429, {"error": "too many failed attempts"}
    token = config.load_config().get("token")
    if not token:
        return 403, {"error": "this tablet is not paired"}
    ok, reason = _verifier(token).verify(method, path, body, headers)
    if not ok:
        if reason != "clock skew":
            LIMITER.fail(ip)
        return 401, {"error": "unauthorized", "reason": reason}
    return 200, None


def ping_payload():
    token = config.load_config().get("token")
    return {"app": APP_ID, "version": config.API_VERSION, "id": panel_auth.fingerprint(token) if token else None,
            "model": status.android_model(), "time": time.time()}


def live_state():
    """What can change while the tablet runs: the part of the status the panel's Media and Tablet tabs poll."""
    return {"root": root.available(), "linux": linux.info(), "mode": modes.current_mode(),
            "screensaver": screensaver.state(), "cctv": cctv.status()[2], "audio": audio_state(),
            "job": appstore.STORE_JOB.snapshot()}


def status_payload():
    data = status.tablet_status()
    state = live_state()
    state.pop("job")
    data.update(state, version=config.API_VERSION, app_version=config.APP_VERSION)
    return data


def audio_state():
    ok, text = bridge.send("audio-state")
    return text.strip() if ok and text.strip() else "unknown"


def action_response(body):
    """Runs a remote action. Always returns (http_status, {"success", "message", "data"?})."""
    try:
        ok, message, data = actions.dispatch(body)
    except (ActionError, ValidationError) as exc:
        return 400, {"success": False, "message": str(exc)}
    reply = {"success": ok, "message": message}
    if data is not None:
        reply["data"] = data
    return 200, reply
