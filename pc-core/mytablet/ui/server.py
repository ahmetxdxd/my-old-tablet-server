"""Dashboard server.

Security model (the dashboard can run root commands on the tablet, so it is locked down):
  * Binds to 127.0.0.1 only.
  * No CORS headers: other websites cannot read responses.
  * Every /api/* call needs the per-run session token. The token is embedded in the page this
    server serves, so only pages loaded from this server can use the API.
  * Host header is checked (blocks DNS rebinding), Origin is checked on POST, and POST bodies
    must be application/json (a "simple" cross-site request cannot send that).
  * Actions are an allow-list; every argument is validated against a strict rule. Actions run
    in-process as Python calls; the only processes spawned use argv lists.
"""

import hmac
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .. import actions, adb as adb_mod, config, devices, doctor, link, paths, screen, service, shortcuts, speakers, store
from ..actions import ValidationError

DEFAULT_PORT = 5055
MAX_BODY = 320 * 1024        # a whole panel layout fits (the tablet caps it at 256 KB)
CACHE_SECONDS = 5
JOB_KEEP = 50
INDEX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html")
APP_JS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.js")
APP_TAG = '<script src="/app.js"></script>'      # inlined: the CSP allows inline scripts only
TERMINALS = ("x-terminal-emulator", "konsole", "gnome-terminal", "xfce4-terminal", "kitty", "alacritty", "xterm")
BROWSERS = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "brave", "brave-browser",
            "microsoft-edge", "msedge", "chrome")
WINDOWS_BROWSER_PATHS = (
    r"%ProgramFiles%\Google\Chrome\Application\chrome.exe", r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
    r"%LocalAppData%\Google\Chrome\Application\chrome.exe", r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
    r"%ProgramFiles%\BraveSoftware\Brave-Browser\Application\brave.exe")


def port_from_env():
    return int(os.environ.get("TABLET_DASHBOARD_PORT", DEFAULT_PORT))


# --- jobs: long actions run in a thread; the page polls /api/job ------------------------------------------
class Jobs:
    def __init__(self):
        self.lock = threading.Lock()
        self.jobs = {}

    def start(self, label, work):
        job_id = secrets.token_hex(6)
        job = {"id": job_id, "label": label, "state": "running", "lines": [], "success": None, "started": time.time()}
        with self.lock:
            self.jobs[job_id] = job
            for old in sorted(self.jobs, key=lambda k: self.jobs[k]["started"])[:-JOB_KEEP]:
                del self.jobs[old]

        def run():
            try:
                result = work(lambda text: job["lines"].append(str(text)))
                job["success"] = bool(result.get("success", True)) if isinstance(result, dict) else True
                message = result.get("message") or result.get("output") if isinstance(result, dict) else str(result or "")
                if message:
                    job["lines"].append(str(message))
            except Exception as exc:  # shown to the user in the page
                job["success"] = False
                job["lines"].append(str(exc))
            job["state"] = "done" if job["success"] else "error"

        threading.Thread(target=run, daemon=True).start()
        return job_id

    def get(self, job_id):
        with self.lock:
            job = self.jobs.get(job_id)
        return dict(job, output="\n".join(job["lines"])) if job else None


class TtlCache:
    def __init__(self, seconds=CACHE_SECONDS):
        self.seconds = seconds
        self.items = {}
        self.lock = threading.Lock()

    def get(self, key, loader, fresh=False):
        with self.lock:
            hit = self.items.get(key)
            if hit and not fresh and time.time() - hit[0] < self.seconds:
                return hit[1]
        value = loader()
        with self.lock:
            self.items[key] = (time.time(), value)
        return value

    def clear(self):
        with self.lock:
            self.items.clear()


# --- actions ---------------------------------------------------------------------------------------------------
def result(ok, message):
    return {"success": bool(ok), "message": message, "output": message}


class Dashboard:
    """Holds the action table (the allow-list) and what it needs."""

    def __init__(self, adb=None):
        self.adb = adb or adb_mod.Adb()
        self.cache = TtlCache()
        self.jobs = Jobs()
        self.actions = {}      # name -> (function(body, say) -> result dict, long)
        self._register()

    # -- helpers
    def link_for(self, body):
        device = actions.v_device(body.get("device_id", ""))
        try:
            return link.current(device or None, self.adb)
        except link.LinkError:
            return link.current(device or None, self.adb, fresh=True)

    def tablet(self, name):
        def run(body, say):
            actions.TABLET_ACTIONS[name][1](body)       # validate before touching the tablet
            return normalise(actions.run_tablet_action(name, body, self.link_for(body)))
        return run

    def serial_for(self, body):
        lk = self.link_for(body)
        if not lk.serial:
            raise ValidationError("This needs the tablet to be attached over USB.")
        return lk.serial

    # -- table
    def _register(self):
        long_tablet = {"debloat", "mode"}
        for name in actions.TABLET_ACTIONS:
            self.actions[name] = (self.tablet(name), name in long_tablet)
        add = self.actions.__setitem__
        add("second_screen_start", (self.second_screen_start, True))
        add("second_screen_stop", (lambda b, say: result(True, screen.stop(say=say, adb=self.adb) or "Second screen closed."), True))
        add("speakers_start", (self.speakers_start, False))
        add("speakers_stop", (lambda b, say: result(True, speakers.stop(adb=self.adb)), False))
        add("speakers_status", (lambda b, say: result(True, speakers.status_text()), False))
        add("speakers_cava", (lambda b, say: open_terminal(["speakers", "cava"]), False))
        add("doctor_fix", (self.doctor_fix, True))
        add("store_install", (self.store_install, True))
        add("retro_game", (self.retro_game, True))
        add("update", (lambda b, say: self.run_installer(b, say, update=True), True))
        add("install", (lambda b, say: self.run_installer(b, say, update=False), True))
        add("uninstall", (self.uninstall, True))
        add("battery_guard", (self.battery_guard, False))
        add("shortcut_install", (lambda b, say: result(True, "Launcher created: " + ", ".join(shortcuts.install())), False))
        add("service_install", (lambda b, say: result(True, service.install()), False))
        add("service_status", (lambda b, say: result(True, service.status_text()), False))
        add("open_terminal", (lambda b, say: open_terminal(["terminal"]), False))
        add("pair", (self.pair, False))
        from . import api
        api.register(self)

    def second_screen_start(self, body, say):
        position = actions.v_choice(body.get("position"), actions.POSITIONS, "right", "position")
        mode = actions.v_choice(body.get("mode"), ("auto", "usb", "wifi"), "auto", "mode")
        size = body.get("size") or None
        if size:
            screen.parse_size(str(size))
        device = actions.v_device(body.get("device_id", "")) or None
        return result(True, screen.start(position, mode, size, say=say, adb=self.adb, target=device))

    def speakers_start(self, body, say):
        snap = bool(body.get("snapcast"))
        if snap:
            return result(True, speakers.start_snapcast(self.adb, say))
        passthrough = []
        for tablet in body.get("tablets") or []:
            passthrough += ["--tablet", actions.v_device(tablet)]
        for name, channel in (body.get("channels") or {}).items():
            passthrough += ["--channel", f"{actions.v_device(name)}={actions.v_choice(channel, speakers.CHANNELS, name='channel')}"]
        return result(True, speakers.start_background(passthrough))

    def doctor_fix(self, body, say):
        doctor.auto_fix(self.adb, say=say)
        self.cache.clear()
        return result(True, "Repairs finished.")

    def store_install(self, body, say):
        item_id = actions.v_store_item(body.get("id"))
        lk = self.link_for(body)
        message = store.install(item_id, self.adb, lk.serial, lk, say)
        self.cache.clear()
        return result(True, message or "Installed.")

    def retro_game(self, body, say):
        game = actions.v_choice(body.get("game"), actions.GAMES, name="game")
        return result(True, store.install_and_launch(self.adb, self.serial_for(body), game, say))

    def run_installer(self, body, say, update):
        from .. import installer
        opts = installer.InstallOptions(update=update, yes=True, force=False, serial=actions.v_device(body.get("device_id")) or None)
        inst = installer.Installer(adb=self.adb, say=say)
        plan = inst.plan(opts)
        return result(True, "\n".join(inst.execute(plan)))

    def uninstall(self, body, say):
        from .. import installer
        cleaned, lines = installer.Uninstaller(adb=self.adb, say=say, service_module=service).run(
            actions.v_device(body.get("device_id")) or None)
        return result(cleaned, "\n".join(lines))

    def battery_guard(self, body, say):
        op = actions.v_choice(body.get("op"), ("status", "on", "off"), "status", "op")
        if op != "status":
            config.set_service_setting("battery_guard", op == "on")
        level = None
        try:
            level = (self.link_for(body).status().get("battery") or {}).get("percent")
        except link.LinkError:
            pass
        return result(True, service.guard_status_text(level))

    def pair(self, body, say):
        lk = self.link_for(body)
        agent_url = f"http://{devices.local_address(lk.ip or '1.1.1.1')}:5056"
        return normalise(lk.action("pair", pc_url=agent_url, token=config.token()))


def normalise(res):
    message = res.get("message", "") if isinstance(res, dict) else str(res)
    return {"success": bool(res.get("success")) if isinstance(res, dict) else True, "message": message,
            "output": message, **({"data": res["data"]} if isinstance(res, dict) and res.get("data") else {})}


def open_terminal(args):
    command = [sys.executable, paths.LAUNCHER] + args
    if os.name == "nt":
        subprocess.Popen(["cmd", "/c", "start", "", *command], stdin=subprocess.DEVNULL)
        return result(True, "Terminal opened.")
    term = next((t for t in TERMINALS if shutil.which(t)), None)
    if not term:
        return result(False, "No terminal emulator found. Run yourself: tablet " + " ".join(args))
    subprocess.Popen([term, "-e", *command], stdin=subprocess.DEVNULL)
    return result(True, f"Terminal launched ({term}).")


# --- HTTP ---------------------------------------------------------------------------------------------------------
def make_handler(app, token, allowed_hosts, allowed_origins):
    class Handler(BaseHTTPRequestHandler):
        server_version = "TabletDashboard"
        sys_version = ""

        def log_message(self, fmt, *args):
            sys.stderr.write("[dashboard] %s\n" % (fmt % args))

        def end_headers(self):
            self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; "
                             "style-src 'unsafe-inline'; connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'")
            super().end_headers()

        def send_json(self, data, status=200):
            try:
                payload = json.dumps(data).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def host_ok(self):
            return self.headers.get("Host", "") in allowed_hosts

        def token_ok(self):
            return hmac.compare_digest(self.headers.get("X-Tablet-Token", "").encode(), token.encode())

        def guard_api(self, is_post):
            if not self.host_ok():
                self.send_json({"error": "Forbidden host"}, 403)
                return False
            if not self.token_ok():
                self.send_json({"error": "Missing or invalid session token. Reload the dashboard page."}, 401)
                return False
            if is_post:
                origin = self.headers.get("Origin")
                if origin is not None and origin not in allowed_origins:
                    self.send_json({"error": "Forbidden origin"}, 403)
                    return False
                if not self.headers.get("Content-Type", "").lower().startswith("application/json"):
                    self.send_json({"error": "Content-Type must be application/json"}, 415)
                    return False
            return True

        def read_body(self):
            try:
                length = int(self.headers.get("Content-Length", 0))
            except ValueError:
                length = 0
            if length <= 0:
                return {}
            if length > MAX_BODY:
                raise ValidationError("Request body too large")
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                raise ValidationError("Body must be valid JSON")
            if not isinstance(body, dict):
                raise ValidationError("Body must be a JSON object")
            return body

        def do_OPTIONS(self):
            self.send_json({"error": "Method not allowed"}, 405)

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path in ("/", "/index.html"):
                return self.serve_index()
            if not parsed.path.startswith("/api/"):
                return self.send_json({"error": "Not Found"}, 404)
            if not self.guard_api(False):
                return
            query = urllib.parse.parse_qs(parsed.query)
            try:
                self.send_json(self.api_get(parsed.path, query))
            except ValidationError as exc:
                self.send_json({"success": False, "message": str(exc), "output": str(exc)}, 400)
            except (link.LinkError, adb_mod.AdbError) as exc:
                self.send_json(result(False, str(exc)))
            except KeyError:
                self.send_json({"error": "Not Found"}, 404)

        def api_get(self, path, query):
            fresh = "fresh" in query
            if path == "/api/devices":
                return {"devices": app.cache.get("devices", lambda: devices.scan(app.adb), fresh)}
            if path == "/api/doctor":
                def load():
                    checks = doctor.run_checks(app.adb)
                    return dict(doctor.summary(checks), checks=[dict(c._asdict()) for c in checks])
                return app.cache.get("doctor", load, fresh)
            if path == "/api/status":
                device = actions.v_device((query.get("device") or [""])[0])
                return app.actions["status_text"][0]({"device_id": device}, lambda text: None)
            if path == "/api/store":
                return self.store_listing()
            if path == "/api/store/search":
                serial = None
                try:
                    serial = adb_mod.resolve_serial(app.adb, actions.v_device((query.get("device_id") or [""])[0]) or None)
                except (adb_mod.AdbError, ValidationError):
                    pass
                sdk, abis = store.device_profile(app.adb, serial)
                try:
                    return {"items": store.search((query.get("q") or [""])[0][:80], sdk, abis)}
                except store.StoreError as exc:
                    raise ValidationError(str(exc))
            if path == "/api/battery":
                return {"status": service.guard_status_text()}
            if path == "/api/info":
                return {"platform": sys.platform, "second_screen": bool(shutil.which("krfb-virtualmonitor") and shutil.which("kscreen-doctor")),
                        "speakers": bool(shutil.which("parec") or shutil.which("pw-record")),
                        "terminal": True, "speakers_running": speakers.is_running(), "service": service.status_text()}
            if path == "/api/job":
                job = app.jobs.get((query.get("id") or [""])[0])
                if not job:
                    raise KeyError(path)
                return job
            from . import api
            data = api.get(app, path, query)
            if data is None:
                raise KeyError(path)
            return data

        def store_listing(self):
            serial = None
            packages = None
            try:
                lk = link.current(None, app.adb)
                serial = lk.serial
                packages = app.adb.packages(serial) if serial else None
            except link.LinkError:
                pass
            return {"device": serial, "items": store.listing(packages)}

        def do_POST(self):
            path = urllib.parse.urlparse(self.path).path
            if not path.startswith("/api/"):
                return self.send_json({"error": "Not Found"}, 404)
            if not self.guard_api(True):
                return
            try:
                self.send_json(self.api_post(path, self.read_body()))
            except (ValidationError, ValueError) as exc:
                self.send_json({"success": False, "message": str(exc), "output": str(exc)}, 400)
            except KeyError:
                self.send_json({"error": "Not Found"}, 404)

        def api_post(self, path, body):
            if path == "/api/set_active":
                device_id = actions.v_device(body.get("device_id", ""))
                if not device_id:
                    raise ValidationError("No device_id provided")
                app.cache.clear()
                return result(True, devices.set_active(device_id))
            if path == "/api/connect_wifi":
                ip = actions.v_ip(body.get("ip", ""))
                port = actions.v_int(body.get("port"), 1, 65535, "port", default=devices.ADB_TCP_PORT)
                app.cache.clear()
                return result(True, devices.connect_wifi(ip, port, app.adb))
            if path == "/api/scan_network":
                hits = devices.scan_network()
                app.cache.clear()
                return result(True, f"Found {len(hits)} tablet(s): {', '.join(hits) or 'none'}")
            if path == "/api/action":
                return self.run_action(body)
            raise KeyError(path)

        def run_action(self, body):
            name = body.get("action", "")
            entry = app.actions.get(name) if isinstance(name, str) else None
            if entry is None:
                raise ValidationError(f"Unknown action: {name}")
            function, is_long = entry
            actions.v_device(body.get("device_id", ""))      # validated before anything runs
            if is_long:
                self._validate_dry(name, body)
                return {"job": app.jobs.start(name, lambda say: function(body, say))}
            try:
                return function(body, lambda text: None)
            except (link.LinkError, speakers.SpeakerError, screen.ScreenError, store.StoreError, adb_mod.AdbError) as exc:
                return result(False, str(exc))

        def _validate_dry(self, name, body):
            """Long jobs report argument errors at once (400), not later inside the job."""
            if name in actions.TABLET_ACTIONS:
                actions.TABLET_ACTIONS[name][1](body)
            elif name == "second_screen_start":
                actions.v_choice(body.get("position"), actions.POSITIONS, "right", "position")
                actions.v_choice(body.get("mode"), ("auto", "usb", "wifi"), "auto", "mode")
                if body.get("size"):
                    screen.parse_size(str(body.get("size")))
            elif name == "store_install":
                actions.v_store_item(body.get("id"))
            elif name == "retro_game":
                actions.v_choice(body.get("game"), actions.GAMES, name="game")

        def serve_index(self):
            if not self.host_ok():
                return self.send_json({"error": "Forbidden host"}, 403)
            with open(INDEX, encoding="utf-8") as handle:
                html = handle.read().replace("__TABLET_TOKEN__", token)
            with open(APP_JS, encoding="utf-8") as handle:
                html = html.replace(APP_TAG, "<script>\n" + handle.read().replace("</script", "<\\/script") + "\n</script>")
            payload = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    return Handler


def create_server(port=None, adb=None):
    """A ready-to-serve server on 127.0.0.1 with its own session token (`.session_token`)."""
    port = port or port_from_env()
    token = secrets.token_urlsafe(32)
    app = Dashboard(adb)
    handler = make_handler(app, token, {f"127.0.0.1:{port}", f"localhost:{port}"},
                           {f"http://127.0.0.1:{port}", f"http://localhost:{port}"})
    httpd = ThreadingHTTPServer(("127.0.0.1", port), handler)
    httpd.session_token = token
    httpd.app = app
    return httpd


def serve(port=None):
    httpd = create_server(port)
    print(f"Dashboard: http://127.0.0.1:{httpd.server_address[1]}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
    finally:
        httpd.server_close()


# --- starting it and opening a window ------------------------------------------------------------------------------
def server_running(port):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=1.5) as response:
            return response.status == 200
    except OSError:
        return False


def start_detached(port):
    log = open(config.path("dashboard.log"), "ab")
    kwargs = {"stdin": subprocess.DEVNULL, "stdout": log, "stderr": log}
    if os.name == "nt":
        kwargs["creationflags"] = 0x00000008 | 0x00000200
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen([sys.executable, paths.LAUNCHER, "ui", "--serve", "--port", str(port)], **kwargs)
    for _ in range(40):
        if server_running(port):
            return True
        time.sleep(0.25)
    return False


def find_app_browser():
    for name in BROWSERS:
        found = shutil.which(name)
        if found:
            return found
    for template in WINDOWS_BROWSER_PATHS:
        candidate = os.path.expandvars(template)
        if os.path.exists(candidate):
            return candidate
    return None


def open_window(url):
    """Chrome/Chromium/Brave/Edge `--app=` window, else the default browser."""
    browser = find_app_browser()
    if browser:
        subprocess.Popen([browser, f"--app={url}", "--window-size=1200,850"], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    return webbrowser.open(url)


def main_ui(args):
    port = port_from_env()
    if "--port" in args:
        port = int(args[args.index("--port") + 1])
    if "--serve" in args:
        serve(port)
        return 0
    if not server_running(port) and not start_detached(port):
        print(f"The dashboard server did not start on port {port}; see {config.path('dashboard.log')}", file=sys.stderr)
        return 1
    url = f"http://127.0.0.1:{port}"
    if "--no-open" not in args and not open_window(url):
        print(f"Open this address in your browser: {url}")
    else:
        print(f"Dashboard: {url}")
    return 0
