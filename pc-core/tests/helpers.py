"""Test doubles: a fake adb runner and a fake tablet HTTP server."""

import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PC_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, PC_DIR)

from mytablet import adb as adb_mod  # noqa: E402
from mytablet import panel_auth  # noqa: E402

TOKEN = "ab" * 32


class ConfigDirCase(unittest.TestCase):
    """Every test gets its own private config directory."""

    def setUp(self):
        self._saved = os.environ.get("TABLET_CONFIG_DIR")
        self.config_root = tempfile.mkdtemp(prefix="mytablet-test-")
        os.environ["TABLET_CONFIG_DIR"] = os.path.join(self.config_root, "cfg")
        from mytablet import config
        config.set_runtime_device(None)
        for name in ("TABLET_DEVICE", "ANDROID_SERIAL"):
            os.environ.pop(name, None)

    def tearDown(self):
        shutil.rmtree(self.config_root, ignore_errors=True)
        if self._saved is None:
            os.environ.pop("TABLET_CONFIG_DIR", None)
        else:
            os.environ["TABLET_CONFIG_DIR"] = self._saved


def probe_text(model="SM-T210", android="4.4.2", cap="87", ip="192.168.1.50", linux=False, app=True, root=False,
               temp="310", size="Physical size: 800x1280", version="3.0.0"):
    lines = ["@@model", model, "@@android", android, "@@cap", cap, "@@level", "", "@@bstat", "Charging",
             "@@temp", temp, "@@ip", f"    inet {ip}/24 brd 192.168.1.255 scope global wlan0" if ip else "",
             "@@size", size, "@@linux", "yes" if linux else "",
             "@@app", f"package:{adb_mod.PACKAGE}" if app else "", "@@appver", f"    versionName={version}" if app else "",
             "@@root", "uid=0(root) gid=0(root)" if root else ""]
    return "\n".join(lines) + "\n"


class FakeRunner:
    """Behaves like `adb` for the calls the app makes; records every argv."""

    def __init__(self, devices=None):
        self.devices = devices or {}      # serial -> dict(state, linux, app, root, probe kwargs)
        self.calls = []
        self.pushed = {}                  # remote path -> bytes of the local file at push time
        self.forwards = []                # (serial, local, remote)
        self.shell_log = []
        self.install_ok = True
        self.date_offset = "+0300"

    def __call__(self, argv, timeout, stdin_bytes=None):
        self.calls.append(list(argv))
        args = argv[1:]
        serial = None
        if args[:1] == ["-s"]:
            serial, args = args[1], args[2:]
        cmd = args[0] if args else ""
        if cmd == "version":
            return adb_mod.Result(0, "Android Debug Bridge version 1.0.41\n", "")
        if cmd == "devices":
            rows = "".join(f"{s}\t{d.get('state', 'device')}\n" for s, d in self.devices.items())
            return adb_mod.Result(0, "List of devices attached\n" + rows, "")
        if cmd == "forward" and args[1] == "--list":
            return adb_mod.Result(0, "".join(f"{s} tcp:{l} tcp:{r}\n" for s, l, r in self.forwards), "")
        if cmd == "forward":
            self.forwards.append((serial, int(args[1][4:]), int(args[2][4:])))
            return adb_mod.Result(0, "", "")
        if cmd == "install":
            return adb_mod.Result(0 if self.install_ok else 1, "Success\n" if self.install_ok else "Failure [X]\n", "")
        if cmd == "push":
            local, remote = args[1], args[2]
            if os.path.isfile(local):
                with open(local, "rb") as handle:
                    self.pushed[remote] = handle.read()
            else:
                self.pushed[remote] = b""
            return adb_mod.Result(0, "1 file pushed\n", "")
        if cmd == "shell":
            return self._shell(serial, args[1])
        return adb_mod.Result(0, "", "")

    def _shell(self, serial, command):
        self.shell_log.append((serial, command))
        dev = self.devices.get(serial, {})
        if command == adb_mod.OWNERSHIP_SCRIPT:
            out = ("linux\n" if dev.get("linux") else "") + (f"package:{adb_mod.PACKAGE}\n" if dev.get("app") else "")
            return adb_mod.Result(0, out, "")
        if command == adb_mod.PROBE_SCRIPT:
            return adb_mod.Result(0, probe_text(linux=dev.get("linux", False), app=dev.get("app", False),
                                                root=dev.get("root", False), **dev.get("probe", {})), "")
        if command == "date +%z":
            return adb_mod.Result(0, self.date_offset + "\n", "")
        if command == "su -c id":
            return adb_mod.Result(0, "uid=0(root)\n" if dev.get("root") else "", "")
        if command.startswith("ls /sdcard/Screensavers"):
            return adb_mod.Result(0, "", "")
        if command.startswith("pm list packages"):
            return adb_mod.Result(0, "package:org.videolan.vlc\n", "")
        return adb_mod.Result(0, "", "")


class FakeTablet:
    """A tablet server on loopback: Contract B endpoints, signed with TOKEN."""

    def __init__(self, token=TOKEN, clock_skew=0.0, root=True, replies=None):
        self.token = token
        self.verifier = panel_auth.Verifier(token)
        self.clock_skew = clock_skew
        self.root = root
        self.replies = replies or {}
        self.actions = []
        self.health = {"ok": True, "hermes": "0.22.5", "job_running": False, "job": "", "job_ok": None}
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, data, status=200):
                payload = json.dumps(data).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self):
                path = self.path.split("?")[0]
                if path == "/api/ping":
                    return self.reply({"app": "my-tablet-server", "version": 3, "id": panel_auth.fingerprint(outer.token),
                                       "model": "Fake", "time": time.time() + outer.clock_skew})
                if path == "/api/health":
                    return self.reply(outer.health)
                if path == "/api/remote/status":
                    ok, reason = outer.verifier.verify("GET", self.path, b"", self.headers)
                    if not ok:
                        return self.reply({"error": "unauthorized", "reason": reason}, 401)
                    return self.reply({"battery": {"percent": 60, "status": "Charging"}, "root": outer.root,
                                       "linux": {"installed": True, "running": True, "ssh": True}, "version": 3})
                self.reply({"error": "not found"}, 404)

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                ok, reason = outer.verifier.verify("POST", self.path, body, self.headers)
                if not ok:
                    return self.reply({"error": "unauthorized", "reason": reason}, 401)
                data = json.loads(body.decode())
                outer.actions.append(data)
                self.reply(outer.replies.get(data["action"], {"success": True, "message": "ok"}))

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
