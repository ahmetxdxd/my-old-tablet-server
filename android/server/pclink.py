"""The optional paired PC: this tablet is the client of the PC agent (signed requests, port 5056)."""

import concurrent.futures
import ipaddress
import json
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.request

import panel_auth
from common import ActionError, local_ip, port_open
from config import AGENT_PORT, load_config, save_config

PC_ACTIONS = {
    "media_play_pause", "media_next", "media_previous", "media_stop",
    "volume_set", "volume_up", "volume_down", "volume_mute",
    "lock", "screen_off", "suspend", "notify", "poweroff", "reboot",
    "stereo_start", "stereo_stop", "second_screen_stop", "kill", "shortcut",
}
PAIR_URL_RE = re.compile(r"^http://[A-Za-z0-9.\-]+(:\d{1,5})?$")
PAIR_TOKEN_RE = re.compile(r"^[0-9a-f]{64}$")
MAC_RE = re.compile(r"^([0-9a-f]{2}:){5}[0-9a-f]{2}$")
RESCAN_INTERVAL = 60


class PcLink:
    def __init__(self):
        self.offset = 0.0           # PC clock minus tablet clock (tablet clocks are often wrong)
        self.last_ok = 0.0
        self.last_scan = 0.0
        self.scanning = False

    # -- low level -------------------------------------------------------------------
    def _http(self, base, method, path, body=b"", token=None, timeout=4):
        headers = {}
        if token:
            headers = panel_auth.sign(token, method, path, body, now=time.time() + self.offset)
        if body:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(base + path, data=body or None, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, json.loads(resp.read().decode() or "{}")
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read().decode() or "{}")
            except ValueError:
                return exc.code, {}

    def _sync_clock(self, base):
        try:
            status, data = self._http(base, "GET", "/api/ping", timeout=3)
            if status == 200 and "time" in data:
                self.offset = float(data["time"]) - time.time()
                return data
        except (OSError, ValueError):
            pass
        return None

    # -- public ----------------------------------------------------------------------
    def request(self, method, path, payload=None):
        cfg = load_config()
        base, token = cfg.get("pc_url"), cfg.get("token")
        if not base or not token:
            return {"paired": False, "online": False, "error": "Not paired yet"}
        body = json.dumps(payload).encode() if payload is not None else b""
        try:
            ping = self._sync_clock(base)
            if ping is None:
                raise OSError("agent unreachable")
            if ping.get("id") and ping["id"] != panel_auth.fingerprint(token):
                return {"paired": True, "online": False, "error": "Another PC answers at this address (re-pair)"}
            status, data = self._http(base, method, path, body, token)
        except (OSError, ValueError) as exc:
            self._maybe_rescan(cfg)
            return {"paired": True, "online": False, "error": "PC unreachable", "detail": str(exc),
                    "pc_name": cfg.get("pc_name"), "can_wake": bool(cfg.get("pc_mac"))}
        if status == 401:
            return {"paired": True, "online": True, "error": "Pairing token rejected (re-pair)", "auth": False}
        if status != 200:
            return {"paired": True, "online": True, "error": data.get("message") or data.get("error") or f"HTTP {status}"}
        self.last_ok = time.time()
        if ping.get("mac") and ping["mac"] != cfg.get("pc_mac"):
            cfg["pc_mac"] = ping["mac"]
            cfg["pc_name"] = ping.get("hostname", cfg.get("pc_name"))
            save_config(cfg)
        return {"paired": True, "online": True, "data": data, "pc_name": ping.get("hostname")}

    def download(self, path, dest, expected_sha, progress=None, timeout=900):
        """A file from the PC agent (signed GET) into dest. It must match expected_sha (from the catalog
        or from the PC's own F-Droid lookup). Raises OSError when the PC cannot be reached or refuses."""
        import hashlib
        cfg = load_config()
        base, token = cfg.get("pc_url"), cfg.get("token")
        if not base or not token:
            raise OSError("this tablet is not paired with a PC")
        if self._sync_clock(base) is None:
            raise OSError("the PC is not reachable")
        headers = panel_auth.sign(token, "GET", path, b"", now=time.time() + self.offset)
        req = urllib.request.Request(base + path, method="GET", headers=headers)
        tmp, digest, done = dest + ".part", hashlib.sha256(), 0
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp, open(tmp, "wb") as out:
                total = int(resp.headers.get("Content-Length") or 0)
                for chunk in iter(lambda: resp.read(256 * 1024), b""):
                    out.write(chunk)
                    digest.update(chunk)
                    done += len(chunk)
                    if progress and total:
                        progress(done, total)
        except urllib.error.HTTPError as exc:
            try:
                reason = json.loads(exc.read().decode() or "{}").get("error")
            except ValueError:
                reason = None
            raise OSError(reason or f"the PC answered {exc.code}") from None
        if digest.hexdigest() != expected_sha:
            os.remove(tmp)
            raise ValueError("the file from the PC does not match the checksum; it was discarded")
        os.replace(tmp, dest)
        self.last_ok = time.time()
        return dest

    def online(self, within=180):
        """Whether the PC answered lately (no network call)."""
        return time.time() - self.last_ok < within

    # -- discovery -------------------------------------------------------------------
    def scan(self, want_id=None, timeout=0.35):
        """Find PC agents on the tablet's /24. Returns [{url, hostname, id}]."""
        ip = local_ip()
        if not ip:
            return []
        net = ipaddress.ip_network(ip + "/24", strict=False)
        hosts = [str(h) for h in net.hosts() if str(h) != ip]
        found = []

        def probe(host):
            if not port_open(host, AGENT_PORT, timeout):
                return None
            try:
                status, data = self._http(f"http://{host}:{AGENT_PORT}", "GET", "/api/ping", timeout=2)
            except (OSError, ValueError):
                return None
            if status == 200 and data.get("app") == "my-tablet-pc-agent":
                return {"url": f"http://{host}:{AGENT_PORT}", "hostname": data.get("hostname"), "id": data.get("id"),
                        "mac": data.get("mac")}
            return None

        with concurrent.futures.ThreadPoolExecutor(max_workers=48) as pool:
            for result in pool.map(probe, hosts):
                if result and (not want_id or result["id"] == want_id):
                    found.append(result)
        return found

    def _maybe_rescan(self, cfg):
        """PC moved to another IP (DHCP)? Look for the same agent id, at most once a minute."""
        token = cfg.get("token")
        if not token or self.scanning or time.time() - self.last_scan < RESCAN_INTERVAL:
            return
        self.last_scan = time.time()
        self.scanning = True

        def work():
            try:
                hits = self.scan(want_id=panel_auth.fingerprint(token))
                if hits and hits[0]["url"] != cfg.get("pc_url"):
                    fresh = load_config()
                    fresh["pc_url"] = hits[0]["url"]
                    save_config(fresh)
                    print(f"[panel] PC agent moved, now {hits[0]['url']}", flush=True)
            finally:
                self.scanning = False

        threading.Thread(target=work, daemon=True).start()


PC = PcLink()


def pair(pc_url, token):
    """Stores a new pairing. Raises ActionError when either value is malformed."""
    pc_url, token = str(pc_url or "").strip(), str(token or "").strip()
    if not PAIR_URL_RE.match(pc_url):
        raise ActionError("PC address must look like http://192.168.1.50:5056")
    if not PAIR_TOKEN_RE.match(token):
        raise ActionError("token must be the 64-character hex token from the PC agent")
    cfg = load_config()
    cfg.update({"pc_url": pc_url, "token": token})
    cfg.pop("pc_mac", None)
    save_config(cfg)


def wake_pc():
    mac = load_config().get("pc_mac")
    if not mac or not MAC_RE.match(mac.lower()):
        raise ActionError("PC MAC address unknown yet (it is learned the first time the PC is online)")
    raw = bytes.fromhex(mac.replace(":", ""))
    packet = b"\xff" * 6 + raw * 16
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for target in ("255.255.255.255", re.sub(r"\.\d+$", ".255", local_ip() or "192.168.0.1")):
            sock.sendto(packet, (target, 9))
    finally:
        sock.close()
    return True, "Wake-on-LAN packet sent."


# --------------------------------------------------------------------------------------
# Pairing with the 6-digit code the PC shows (no token typing)
# --------------------------------------------------------------------------------------
CODE_RE = re.compile(r"^\d{6}$")


def pair_with_code(pc_url, code):
    """Claims the pairing token from the PC agent with the code on the PC screen. See panel_auth.claim_*."""
    code = str(code or "").replace(" ", "")
    if not CODE_RE.match(code):
        raise ActionError("Enter the 6-digit code the PC shows (tablet pair, or Pairing in the PC app).")
    candidates = [pc_url] if pc_url else [hit["url"] for hit in PC.scan()]
    if not candidates:
        raise ActionError("No PC agent found on this network. Type the PC address too.")
    last_error = "no answer"
    for base in candidates:
        if not PAIR_URL_RE.match(str(base or "")):
            last_error = "the PC address must look like http://192.168.1.50:5056"
            continue
        nonce = panel_auth.new_nonce()
        try:
            status, data = PC._http(base, "POST", "/api/pair/claim",
                                    json.dumps({"nonce": nonce, "proof": panel_auth.claim_proof(code, nonce)}).encode())
        except (OSError, ValueError) as exc:
            last_error = str(exc)
            continue
        if status != 200:
            last_error = data.get("error") or f"HTTP {status}"
            continue
        try:
            token = panel_auth.claim_open(code, nonce, data)
        except ValueError as exc:
            last_error = str(exc)
            continue
        pair(base, token)
        cfg = load_config()
        cfg["pc_name"] = data.get("hostname") or cfg.get("pc_name")
        save_config(cfg)
        check = panel_auth.fingerprint(token)[:6].upper()
        return True, f"Paired with {data.get('hostname') or base}. Check code: {check} (the PC shows the same).", {"check": check}
    raise ActionError(f"Pairing failed: {last_error}")
