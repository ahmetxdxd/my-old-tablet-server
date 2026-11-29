#!/usr/bin/env python3
"""
My Tablet Server - the server that runs ON the tablet, inside the Tablet Panel app's Python runtime.

  * Local UI (loopback only): the touch panel, a stand-alone home screen with clock themes, weather
    and the Jarvis assistant. Host/Origin/Content-Type checks, a per-run session token embedded in
    the page and a loopback-peer check stop web pages (CSRF, DNS rebinding) and other machines from
    using it. They do not stop another app on the tablet itself: only install apps you trust.
  * PC API (LAN): /api/ping and the HMAC-signed /api/remote/status and /api/remote/action, which
    expose the same action table as the panel (see remote.py).
  * Android things go through the app's bridge (bridge.py), privileged work through `su`
    (root.py, only on rooted tablets).

Zero dependencies (Python 3 stdlib); numpy only for the wake word (wake.py).
"""

import argparse
import hmac
import urllib.parse
import json
import os
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import actions  # noqa: E402
import appstore  # noqa: E402
import assistant  # noqa: E402
import config  # noqa: E402
import feeds  # noqa: E402
import hermes_tools  # noqa: E402
import homeassistant  # noqa: E402
import hub  # noqa: E402
import jarvis  # noqa: E402
import layout  # noqa: E402
import notify  # noqa: E402
import linux  # noqa: E402
import pclink  # noqa: E402
import remote  # noqa: E402
import root  # noqa: E402
import scheduler  # noqa: E402
import status  # noqa: E402
import store  # noqa: E402
import tools  # noqa: E402
import weather  # noqa: E402
from common import ActionError, ValidationError, int_arg  # noqa: E402
from config import PORT, load_config, save_config  # noqa: E402
from features import audio, debloat, modes, screensaver  # noqa: E402

SESSION_TOKEN = secrets.token_urlsafe(24)
MAX_BODY = 16 * 1024
MAX_REMOTE_BODY = 320 * 1024     # a whole layout from the PC editor
PANEL_DIR = os.path.join(HERE, "panel")
STATIC_TYPES = {".js": "application/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
                ".json": "application/json; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png"}
REQUEST_TIMEOUT = 20      # seconds a silent client may hold a thread
CLOCK_THEMES = {"minimal", "neon", "analog", "flip", "retro", "sky"}
LOOPBACK_HOSTS = {"127.0.0.1", "localhost"}


def allowed_hosts():
    return {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}


# --------------------------------------------------------------------------------------
# Start-up chores
# --------------------------------------------------------------------------------------
def apply_clock_offset():
    """Old tablets carry old zone rules and only system apps may change the zone. When the PC found
    the wall clock wrong it leaves the right UTC offset here, for this process and all it starts."""
    offset = load_config().get("utc_offset_min")
    if isinstance(offset, int):
        sign = "-" if offset >= 0 else "+"  # POSIX counts the other way round
        os.environ["TZ"] = f"LOC{sign}{abs(offset) // 60}:{abs(offset) % 60:02d}"
        time.tzset()


def merge_pairing():
    """A new pairing the PC dropped, without losing settings saved on the tablet."""
    path = os.path.join(os.path.dirname(config.CONFIG_PATH), "pairing.json")
    try:
        with open(path, encoding="utf-8") as fh:
            fresh = json.load(fh)
    except (OSError, ValueError):
        return
    cfg = load_config()
    cfg.update(fresh)
    cfg.pop("pc_mac", None)
    save_config(cfg)
    os.remove(path)


def exit_with_parent():
    """The app started this server, so it ends with the app (update, force stop)."""
    parent = os.getppid()
    while os.getppid() == parent:
        time.sleep(5)
    os._exit(0)


def background_startup():
    """Things that have to wait for the rest of the app."""
    threading.Thread(target=exit_with_parent, daemon=True).start()
    merge_pairing()
    apply_clock_offset()
    cfg = load_config()
    # A bundle the PC dropped: Hermes is part of the default setup.
    bundle = os.path.join(store.DROP_DIR, "hermes")
    if os.path.isdir(bundle) and any(n.startswith("hermes-agent-") for n in os.listdir(bundle)):
        appstore.install_hermes_from_bundle(bundle)
    # Ready to answer without a minute's wait, unless the owner stopped it (it costs about 150 MB)
    if cfg.get("gateway_autostart", True) and jarvis.hermes_ready():
        jarvis.gateway_start()
    if cfg.get("mic_enabled"):
        try:
            assistant.VOICE.start()
        except ActionError as exc:
            print(f"[voice] {exc}", flush=True)
    try:
        linux.retire_legacy()
    except (ActionError, OSError) as exc:
        print(f"[linux] legacy cleanup skipped: {exc}", flush=True)
    if not root.available():
        import userland
        userland.autostart()
    apply_boot_mode()


def apply_boot_mode():
    """The Server modes tool's "Mode after boot" (root)."""
    wanted = tools.values("modes").get("default")
    if wanted in ("linux", "hybrid", "android") and root.available():
        try:
            actions.dispatch({"action": "mode", "mode": wanted})
        except ActionError as exc:
            print(f"[modes] boot mode skipped: {exc}", flush=True)


def start_background_jobs():
    """Clocks of their own: alarms and schedules, the mailbox, and telling panels about new layouts."""
    layout.on_change(lambda rev: notify.signal("layout", {"revision": rev}))
    scheduler.start()
    debloat.start_auto_clean()
    threading.Thread(target=hermes_tools.mail_check_loop, daemon=True, name="mail").start()


# --------------------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "TabletPanel"
    sys_version = ""
    timeout = REQUEST_TIMEOUT

    def log_message(self, fmt, *args):
        sys.stderr.write("[panel] %s\n" % (fmt % args))

    @property
    def peer(self):
        return self.client_address[0]

    def send_body(self, payload, content_type, status_code=200):
        self.send_response(status_code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(payload)

    def reply(self, data, status_code=200):
        self.send_body(json.dumps(data).encode(), "application/json", status_code)

    # -- guards ----------------------------------------------------------------------
    def host_ok(self, any_port=False):
        host = self.headers.get("Host", "")
        if any_port:
            return host.rsplit(":", 1)[0] in LOOPBACK_HOSTS
        return host in allowed_hosts()

    def local_only(self, any_port=False):
        """The panel's own pages: loopback peer and a loopback Host header."""
        if not remote.is_loopback(self.peer) or not self.host_ok(any_port):
            self.reply({"error": "forbidden"}, 403)
            return False
        return True

    def guard(self, is_post):
        if not self.local_only():
            return False
        supplied = self.headers.get("X-Panel-Session", "")
        if not hmac.compare_digest(supplied.encode(), SESSION_TOKEN.encode()):
            self.reply({"error": "invalid session; reload the panel"}, 401)
            return False
        if is_post:
            origin = self.headers.get("Origin")
            if origin is not None and origin not in {f"http://{h}" for h in allowed_hosts()}:
                self.reply({"error": "forbidden origin"}, 403)
                return False
            if not self.headers.get("Content-Type", "").lower().startswith("application/json"):
                self.reply({"error": "content type must be application/json"}, 415)
                return False
        return True

    def read_body(self, limit=MAX_BODY):
        try:
            length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            length = 0
        if length <= 0:
            return b""
        if length > limit:
            raise ValidationError("body too large")
        return self.rfile.read(length)

    @staticmethod
    def parse_json(raw):
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode())
        except (ValueError, UnicodeDecodeError):
            raise ValidationError("body must be JSON")
        if not isinstance(data, dict):
            raise ValidationError("body must be an object")
        return data

    def signed(self, method, raw):
        """The PC API's check. Replies with the error itself and returns False when refused."""
        code, error = remote.authenticate(self.peer, method, self.path, raw, self.headers)
        if code != 200:
            self.reply(error, code)
        return code == 200

    # -- GET -------------------------------------------------------------------------
    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/api/ping":
            if not remote.client_allowed(self.peer):
                return self.reply({"error": "forbidden"}, 403)
            return self.reply(remote.ping_payload())
        if path == "/api/remote/status":
            if self.signed("GET", b""):
                self.reply(remote.status_payload())
            return
        if path == "/api/health":  # what the PC installer polls over `adb forward`: no details, no token
            if not self.local_only(any_port=True):
                return
            job = appstore.STORE_JOB.snapshot()
            return self.reply({"ok": True, "hermes": store.hermes_version(), "job_running": job["running"],
                               "job": job["message"], "job_ok": job["ok"], "version": config.API_VERSION})
        if path in ("/", "/index.html"):
            if not self.local_only():
                return
            with open(os.path.join(PANEL_DIR, "index.html"), encoding="utf-8") as fh:
                html = fh.read().replace("__PANEL_SESSION__", SESSION_TOKEN)
            return self.send_body(html.encode(), "text/html; charset=utf-8")
        if path.startswith("/panel/"):
            if not self.local_only():
                return
            return self.static(path[len("/panel/"):])
        if path == "/api/events":
            return self.events()
        if not path.startswith("/api/"):
            return self.reply({"error": "not found"}, 404)
        if not self.guard(False):
            return
        try:
            self.local_get(path, self.query())
        except (ValidationError, ActionError) as exc:
            self.reply({"success": False, "message": str(exc), "error": str(exc)}, 400)

    def query(self):
        return {k: v[-1] for k, v in urllib.parse.parse_qs(self.path.partition("?")[2]).items()}

    def static(self, name):
        """Panel files: plain names in panel/ and panel/widgets/ only."""
        parts = name.split("/")
        ext = os.path.splitext(name)[1]
        if (not 1 <= len(parts) <= 2 or any(not p or p.startswith(".") for p in parts)
                or ext not in STATIC_TYPES or (len(parts) == 2 and parts[0] != "widgets")):
            return self.reply({"error": "not found"}, 404)
        full = os.path.join(PANEL_DIR, *parts)
        if not os.path.isfile(full):
            return self.reply({"error": "not found"}, 404)
        with open(full, "rb") as fh:
            payload = fh.read()
        self.send_response(200)
        self.send_header("Content-Type", STATIC_TYPES[ext])
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(payload)

    def events(self):
        """The live stream. EventSource cannot send headers, so the session token comes in the query."""
        if not self.local_only():
            return
        query = self.query()
        if not hmac.compare_digest(query.get("s", "").encode(), SESSION_TOKEN.encode()):
            return self.reply({"error": "invalid session; reload the panel"}, 401)
        topics = hub.parse_topics(query.get("topics"))
        since = int(query["since"]) if query.get("since", "").isdigit() else None
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.connection.settimeout(None)

        def write(data):
            self.wfile.write(data)
            self.wfile.flush()
        try:
            hub.stream(write, topics, since)
        except (OSError, ValueError):
            pass   # the page went away
        self.close_connection = True

    def local_get(self, path, query):
        if path == "/api/layout":
            return self.reply({"layout": layout.current(), "state": layout.load_state(), "revision": layout.revision(),
                               "root": root.available(), "actions": actions.available_names(), "low_memory": status.low_memory(),
                               "utc_offset_min": load_config().get("utc_offset_min")})
        if path == "/api/data":
            since = int(query["since"]) if query.get("since", "").isdigit() else None
            return self.reply(hub.snapshot(hub.parse_topics(query.get("topics")), since))
        if path == "/api/tools":
            return self.reply(tools.all_status())
        if path.startswith("/api/tool/"):
            return self.reply(tools.describe(path.rsplit("/", 1)[1]))
        if path == "/api/feed":
            urls = [u.strip() for u in query.get("urls", "").split("\n") if u.strip()]
            return self.reply(feeds.feeds(urls, int_arg(query, "count", 1, 50, 10)))
        if path == "/api/rates":
            out = feeds.rates(query.get("base"), query.get("symbols", "").split())
            out["crypto"] = feeds.crypto(query.get("crypto", "").split(), query.get("base"))
            return self.reply(out)
        if path == "/api/ha":
            return self.reply(homeassistant.states(query.get("ids", "").split()))
        if path == "/api/tablet":
            data = status.tablet_status()
            data["mode"] = modes.current_mode()
            return self.reply(data)
        if path == "/api/state":
            return self.reply(remote.live_state())
        if path == "/api/pc":
            return self.reply(pclink.PC.request("GET", "/api/status"))
        if path == "/api/weather":
            return self.reply(weather.get_weather())
        if path == "/api/jarvis":
            return self.reply(assistant.jarvis_state())
        if path == "/api/store":
            return self.reply(appstore.store_listing())
        if path == "/api/store/search":
            return self.reply(appstore.search(query.get("q", "")))
        if path.startswith("/api/hermes/report/"):
            try:
                return self.reply({"report": jarvis.hermes_report(path.rsplit("/", 1)[1])})
            except ValueError:
                return self.reply({"error": "not found"}, 404)
        if path == "/api/settings":
            return self.reply(self.settings_payload())
        if path == "/api/pair":
            cfg = load_config()
            return self.reply({"paired": bool(cfg.get("pc_url") and cfg.get("token")), "pc_url": cfg.get("pc_url"),
                               "pc_name": cfg.get("pc_name"), "can_wake": bool(cfg.get("pc_mac"))})
        self.reply({"error": "not found"}, 404)

    @staticmethod
    def settings_payload():
        cfg = load_config()
        return {"clock_theme": cfg.get("clock_theme", "minimal"), "idle_clock": cfg.get("idle_clock", 3),
                "location": cfg.get("location"), "language": weather.language(),
                "utc_offset_min": cfg.get("utc_offset_min"),
                "root": root.available(), "actions": actions.available_names(), "mode": modes.current_mode(),
                "linux": linux.info(), "radio": sorted(audio.RADIO_PRESETS),
                "screensavers": screensaver.kind_names()}

    # -- POST ------------------------------------------------------------------------
    def do_POST(self):
        path = self.path.split("?", 1)[0]
        if path == "/api/remote/action":
            return self.remote_action()
        if not path.startswith("/api/"):
            return self.reply({"error": "not found"}, 404)
        if not self.guard(True):
            return
        try:
            self.local_post(path, self.parse_json(self.read_body()))
        except (ValidationError, ActionError) as exc:
            self.reply({"success": False, "message": str(exc)}, 400)

    def remote_action(self):
        try:
            raw = self.read_body(MAX_REMOTE_BODY)
        except ValidationError as exc:
            return self.reply({"success": False, "message": str(exc)}, 413)
        if not self.signed("POST", raw):
            return
        try:
            body = self.parse_json(raw)
        except ValidationError as exc:
            return self.reply({"success": False, "message": str(exc)}, 400)
        code, reply = remote.action_response(body)
        self.reply(reply, code)

    def local_post(self, path, body):
        if path == "/api/widget/state":
            return self.reply({"success": True, "value": layout.set_state(body.get("id"), body.get("value"))})
        if path.startswith("/api/tool/"):
            tool_id = path.rsplit("/", 1)[1]
            if "action" in body:
                ok, message, data = tools.run_action(tool_id, body.get("action"), body.get("args"))
                return self.reply({"success": ok, "message": message, **({"data": data} if data is not None else {})})
            return self.reply(tools.set_values(tool_id, body.get("values")))
        if path == "/api/layout/page":
            if body.get("op"):         # the page editor: move, hide, show, rename, icon, delete
                return self.reply({"success": True, "layout": layout.edit_page(str(body["op"]), str(body.get("page", "")),
                                                                               body.get("value"))})
            return self.reply({"success": True, "layout": layout.apply_template(str(body.get("template", "")))})
        if path == "/api/layout/settings":
            return self.reply({"success": True, "layout": layout.update_settings(body.get("settings"))})
        if path == "/api/mail":
            return self.reply(self.mail(body))
        if path == "/api/tasks":
            return self.reply({"success": True, "message": hermes_tools.task_action(str(body.get("op", "")), body)})
        if path == "/api/server/service":
            ok, message = tools.service_action(body.get("name"), body.get("op"))
            return self.reply({"success": ok, "message": message})
        if path == "/api/notify":
            notify.clear()
            return self.reply({"success": True, "message": "Cleared."})
        if path == "/api/radio/play":
            ok, message, _data = tools.play_station(str(body.get("station", ""))[:500])
            return self.reply({"success": ok, "message": message})
        if path == "/api/alarm":
            op = body.get("op")
            if op == "snooze":
                return self.reply({"success": True, "message": scheduler.snooze()})
            scheduler.stop_ringing()
            return self.reply({"success": True, "message": "Alarm stopped."})
        if path == "/api/ha/toggle":
            ok, message = homeassistant.toggle(body.get("entity"))
            return self.reply({"success": ok, "message": message})
        if path == "/api/tablet/action":
            ok, message, data = actions.dispatch(body)
            return self.reply({"success": ok, "message": message, **({"data": data} if data is not None else {})})
        if path == "/api/pc/action":
            return self.reply(self.pc_action(body))
        if path == "/api/jarvis/chat":
            return self.reply(self.jarvis_chat(body))
        if path == "/api/jarvis/action":
            ok, message = assistant.jarvis_action(body)
            return self.reply({"success": ok, "message": message})
        if path == "/api/store/install":
            appstore.start_store_install(str(body.get("id", ""))[:160])
            return self.reply({"success": True, "message": "Installing…"})
        if path == "/api/store/open":
            return self.reply({"success": True, "message": appstore.open_app(body.get("package"))})
        if path == "/api/store/uninstall":
            return self.reply({"success": True, "message": appstore.uninstall_app(body.get("package"))})
        if path == "/api/jarvis/key":
            return self.reply(self.jarvis_key(body))
        if path == "/api/settings":
            return self.reply(self.save_settings(body))
        if path == "/api/pc/wake":
            ok, message = pclink.wake_pc()
            return self.reply({"success": ok, "message": message})
        if path == "/api/pair/scan":
            return self.reply({"found": pclink.PC.scan()})
        if path == "/api/pair/set":
            pclink.pair(body.get("pc_url"), body.get("token"))
            return self.reply({"success": True, "message": "Paired."})
        self.reply({"error": "not found"}, 404)

    @staticmethod
    def mail(body):
        op = body.get("op")
        if op == "check":
            return dict(hermes_tools.MAIL.check(), success=True)
        if op == "read":
            return {"success": True, "message": hermes_tools.MAIL.body(body.get("uid"))}
        if op == "summarize":
            return dict(hermes_tools.summarize(body.get("uid")), success=True)
        if op == "draft":
            return dict(hermes_tools.draft_reply(body.get("uid"), str(body.get("hint", ""))[:300]), success=True)
        if op == "send":
            if body.get("confirmed") is not True:
                raise ValidationError("sending needs a confirmation tap")
            return {"success": True, "message": hermes_tools.MAIL.send(body.get("to"), body.get("subject"),
                                                                       body.get("body"), body.get("reply_to_id", ""))}
        raise ValidationError("op must be check, read, summarize, draft or send")

    @staticmethod
    def pc_action(body):
        action = body.get("action")
        if action not in pclink.PC_ACTIONS:
            raise ValidationError("unknown action")
        payload = {"action": action}
        if action == "kill":
            payload["pid"] = int_arg(body, "pid", 1, 4194304)
        if action == "shortcut":
            payload["id"] = str(body.get("id", ""))[:40]
        if action == "volume_set":
            payload["level"] = int_arg(body, "level", 0, 100)
        if action == "notify":
            payload["title"] = str(body.get("title", ""))[:60]
            payload["message"] = str(body.get("message", ""))[:200]
        result = pclink.PC.request("POST", "/api/action", payload)
        if not result.get("online") or result.get("error"):
            return {"success": False, "message": result.get("error", "PC unreachable")}
        return {"success": bool(result["data"].get("success")), "message": result["data"].get("message", "")}

    @staticmethod
    def jarvis_chat(body):
        text = str(body.get("text", ""))[:2000].strip()
        if not text:
            raise ValidationError("message is empty")
        try:
            reply = assistant.jarvis_reply(text)
        except jarvis.BrainError as exc:
            return {"success": False, "message": str(exc)}
        if body.get("speak"):
            jarvis.speak(reply, voice=tools.values("jarvis").get("voice") or jarvis.VOICE)
        return {"success": True, "message": reply}

    @staticmethod
    def jarvis_key(body):
        try:
            model, stt_model = jarvis.set_provider(body.get("provider"), str(body.get("key", "")).strip(),
                                                   str(body.get("url", "")).strip())
        except ValueError as exc:
            raise ValidationError(str(exc))
        note = "" if stt_model else " (this provider has no speech recognition)"
        return {"success": True, "message": f"Saved. Model: {model}{note}"}

    @staticmethod
    def save_settings(body):
        cfg = load_config()
        if "clock_theme" in body:
            if body["clock_theme"] not in CLOCK_THEMES:
                raise ValidationError("unknown clock theme")
            cfg["clock_theme"] = body["clock_theme"]
        if "idle_clock" in body:
            cfg["idle_clock"] = int_arg(body, "idle_clock", 0, 60)
        if body.get("city"):
            try:
                cfg["location"] = weather.geocode(str(body["city"])[:80])
            except (OSError, ValueError, KeyError) as exc:
                raise ValidationError(f"could not look the city up ({type(exc).__name__})")
            weather.forget_place()
        save_config(cfg)
        return {"success": True, "message": "Saved.", "location": cfg.get("location")}


def make_server(port=None, bind="0.0.0.0"):
    return ThreadingHTTPServer((bind, PORT if port is None else port), Handler)


def main():
    parser = argparse.ArgumentParser(description="My Tablet Server")
    parser.add_argument("--open", action="store_true", help="open the panel on the tablet screen and exit")
    parser.add_argument("--set-clock", nargs=2, metavar=("EPOCH", "ZONE"), help="set the Android clock and timezone")
    args = parser.parse_args()
    if args.set_clock or args.open:
        body = ({"action": "set_clock", "epoch": int(args.set_clock[0]), "zone": args.set_clock[1]}
                if args.set_clock else {"action": "open_panel"})
        try:
            ok, message, _data = actions.dispatch(body)
        except (ActionError, ValidationError) as exc:
            ok, message = False, str(exc)
        print(message)
        sys.exit(0 if ok else 1)

    server = make_server()
    threading.Thread(target=background_startup, daemon=True).start()
    start_background_jobs()
    print(f"[panel] Tablet server on 0.0.0.0:{PORT} (panel on http://127.0.0.1:{PORT}/)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
