"""Rules and webhooks: things that happen on the PC (or reach it from the network) show up on the tablet.

A rule watches one condition and, when it turns true, does one thing on the tablet:

  {"id": "r1", "name": "Hot CPU", "enabled": true,
   "when": {"kind": "temp_above", "value": 85, "for": 30},
   "then": {"kind": "notify", "title": "CPU is hot", "message": "{value} °C", "level": "warn"}}

Conditions: cpu_above, ram_above, gpu_above, temp_above (percent / °C), battery_below (PC battery),
process_started / process_stopped (process name), time ("07:30", once a day), music_playing /
music_stopped (playerctl on Linux), app_in_front (process name of the focused window), mic_in_use,
camera_in_use. Checks that this PC cannot answer (see pcsense) never fire.
Actions (the tablet's `panel_push`): notify, value (a value widget), show_page (seconds, 0 = stay).
A rule fires once when its condition becomes true and re-arms when it is false again.

A webhook is an address on the PC agent that another program calls (CI, a script, Home Assistant):

  POST http://<pc>:5056/hook/<id>/<secret>     {"title": "...", "message": "...", "value": "...", "page": "..."}

Webhooks only answer on the local network, like the rest of the agent; the secret is in the address.
Stored in ~/.config/my-tablet-server/rules.json.
"""

import os
import re
import secrets
import subprocess
import threading
import time

from . import compat
from . import config

FILE = "rules.json"
CONDITIONS = ("cpu_above", "ram_above", "gpu_above", "temp_above", "battery_below", "process_started", "process_stopped", "time",
              "music_playing", "music_stopped", "app_in_front", "mic_in_use", "camera_in_use")
NAMED = ("process_started", "process_stopped", "app_in_front")          # the value is a process name
NO_VALUE = ("music_playing", "music_stopped", "mic_in_use", "camera_in_use")
ACTIONS = ("notify", "value", "show_page")
LEVELS = ("info", "ok", "warn", "error")
MAX_RULES = 40
MAX_HOOKS = 20
TICK = 10
ID_RE = re.compile(r"^[rh]\d{1,6}$")
NAME_RE = re.compile(r"^[^\x00-\x1f\x7f]{1,40}$")
KEY_RE = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")
PROC_RE = re.compile(r"^[A-Za-z0-9 ._+-]{1,60}$")
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
SECRET_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


class RuleError(ValueError):
    pass


def load():
    data = config.load_json(FILE, {})
    data = data if isinstance(data, dict) else {}
    return {"enabled": data.get("enabled", True) is not False,
            "rules": [r for r in data.get("rules") or [] if isinstance(r, dict) and ID_RE.match(str(r.get("id", "")))],
            "hooks": [h for h in data.get("hooks") or [] if isinstance(h, dict) and ID_RE.match(str(h.get("id", "")))]}


def save(data):
    config.save_json(FILE, {"enabled": bool(data.get("enabled", True)), "rules": data["rules"][:MAX_RULES],
                            "hooks": data["hooks"][:MAX_HOOKS]})


def _text(value, limit):
    return re.sub(r"[\x00-\x1f\x7f]", " ", str(value or "")).strip()[:limit]


def clean_action(then):
    if not isinstance(then, dict) or then.get("kind") not in ACTIONS:
        raise RuleError("the action is notify, value or show_page")
    kind = then["kind"]
    if kind == "notify":
        title = _text(then.get("title"), 80)
        if not title:
            raise RuleError("a notification needs a title")
        return {"kind": kind, "title": title, "message": _text(then.get("message"), 300),
                "level": then.get("level") if then.get("level") in LEVELS else "info"}
    if kind == "value":
        if not KEY_RE.match(str(then.get("key") or "")):
            raise RuleError("a value name is letters, digits, dots, dashes or underscores")
        return {"kind": kind, "key": then["key"], "value": _text(then.get("value") or "{value}", 120), "label": _text(then.get("label"), 40)}
    page = _text(then.get("page"), 40)
    if not page:
        raise RuleError("name the page to show")
    try:
        seconds = max(0, min(3600, int(then.get("seconds", 60))))
    except (TypeError, ValueError):
        raise RuleError("seconds must be a number")
    return {"kind": kind, "page": page, "seconds": seconds}


def clean_rule(rule):
    if not isinstance(rule, dict):
        raise RuleError("a rule is an object")
    name = _text(rule.get("name"), 40)
    if not name:
        raise RuleError("give the rule a name")
    when = rule.get("when") if isinstance(rule.get("when"), dict) else {}
    kind = when.get("kind")
    if kind not in CONDITIONS:
        raise RuleError("unknown condition")
    value = when.get("value")
    if kind in NO_VALUE:
        value = None
    elif kind in NAMED:
        if not PROC_RE.match(str(value or "")):
            raise RuleError("type the process name, like blender or steam.exe")
        value = str(value)
    elif kind == "time":
        if not TIME_RE.match(str(value or "")):
            raise RuleError("the time looks like 07:30")
        value = str(value)
    else:
        try:
            value = float(value)
        except (TypeError, ValueError):
            raise RuleError("the limit must be a number")
    try:
        hold = max(0, min(3600, int(when.get("for", 0) or 0)))
    except (TypeError, ValueError):
        raise RuleError("'for' is a number of seconds")
    return {"name": name, "enabled": rule.get("enabled", True) is not False,
            "when": {"kind": kind, "value": value, "for": hold}, "then": clean_action(rule.get("then"))}


def clean_hook(hook):
    if not isinstance(hook, dict):
        raise RuleError("a webhook is an object")
    name = _text(hook.get("name"), 40)
    if not name:
        raise RuleError("give the webhook a name")
    then = hook.get("then") if isinstance(hook.get("then"), dict) else {"kind": "notify", "title": name}
    return {"name": name, "then": clean_action(then)}


def _next_id(items, prefix):
    numbers = [int(i["id"][1:]) for i in items]
    return "%s%d" % (prefix, max(numbers, default=0) + 1)


def add_rule(rule):
    data = load()
    if len(data["rules"]) >= MAX_RULES:
        raise RuleError(f"at most {MAX_RULES} rules")
    item = dict(clean_rule(rule), id=_next_id(data["rules"], "r"))
    data["rules"].append(item)
    save(data)
    return item


def add_hook(hook):
    data = load()
    if len(data["hooks"]) >= MAX_HOOKS:
        raise RuleError(f"at most {MAX_HOOKS} webhooks")
    item = dict(clean_hook(hook), id=_next_id(data["hooks"], "h"), secret=secrets.token_urlsafe(18))
    data["hooks"].append(item)
    save(data)
    return item


def replace(kind, item_id, entry):
    data = load()
    key = "rules" if kind == "rule" else "hooks"
    for i, old in enumerate(data[key]):
        if old["id"] == item_id:
            fresh = clean_rule(entry) if kind == "rule" else clean_hook(entry)
            fresh["id"] = item_id
            if kind == "hook":
                fresh["secret"] = old["secret"]
            data[key][i] = fresh
            save(data)
            return fresh
    raise RuleError("not found")


def remove(item_id):
    data = load()
    before = len(data["rules"]) + len(data["hooks"])
    data["rules"] = [r for r in data["rules"] if r["id"] != item_id]
    data["hooks"] = [h for h in data["hooks"] if h["id"] != item_id]
    if len(data["rules"]) + len(data["hooks"]) == before:
        raise RuleError("not found")
    save(data)


def set_enabled(on):
    data = load()
    data["enabled"] = bool(on)
    save(data)


# --------------------------------------------------------------------------------------------------
# Running
# --------------------------------------------------------------------------------------------------
def _fill(text, value):
    return str(text).replace("{value}", "" if value is None else str(value))


def push_body(then, value=None, extra=None):
    """The `panel_push` arguments for an action; `extra` (webhook body) can fill in title/message/value/page."""
    extra = extra or {}
    kind = then["kind"]
    if kind == "notify":
        return {"kind": "notify", "title": _text(extra.get("title") or _fill(then["title"], value), 80),
                "message": _text(extra.get("message") or _fill(then.get("message", ""), value), 300),
                "level": extra.get("level") if extra.get("level") in LEVELS else then.get("level", "info"), "source": "pc"}
    if kind == "value":
        return {"kind": "value", "key": then["key"], "value": _text(extra.get("value") if "value" in extra else _fill(then["value"], value), 120),
                "label": then.get("label") or None}
    return {"kind": "show_page", "page": _text(extra.get("page") or then["page"], 40), "seconds": then.get("seconds", 60)}


def send_to_tablet(body):
    """Runs `panel_push` on the paired tablet. Returns (ok, message)."""
    from . import link
    try:
        reply = link.remote_action("panel_push", **body)
    except Exception as exc:         # link errors, no tablet: a rule must never kill the agent
        return False, str(exc)
    return bool(reply.get("success")), reply.get("message", "")


def process_names():
    names = set()
    if os.name == "nt":
        try:
            out = subprocess.run(["tasklist", "/fo", "csv", "/nh"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **compat.TEXT,
                                 timeout=8, creationflags=0x08000000).stdout
        except (OSError, subprocess.TimeoutExpired):
            return names
        for line in out.splitlines():
            if line.startswith('"'):
                name = line.split('","', 1)[0].strip('"').lower()
                names.add(name)
                names.add(name[:-4] if name.endswith(".exe") else name)
        return names
    for pid in os.listdir("/proc"):
        if pid.isdigit():
            try:
                with open(f"/proc/{pid}/comm", encoding="utf-8", errors="replace") as fh:
                    names.add(fh.read().strip().lower())
            except OSError:
                continue
    return names


def measure(kind, status, procs):
    """(condition is true, the value to show)."""
    if kind == "cpu_above":
        return status["cpu"]["percent"], status["cpu"]["percent"]
    if kind == "ram_above":
        mem = status["memory"]
        pct = round(mem["used"] / mem["total"] * 100) if mem.get("total") else 0
        return pct, pct
    if kind == "gpu_above":
        gpu = status.get("gpu") or {}
        return gpu.get("percent") or 0, gpu.get("percent")
    if kind == "temp_above":
        temps = [t["c"] for t in status.get("temps") or []] + [((status.get("gpu") or {}).get("temp") or 0)]
        top = max(temps) if temps else 0
        return top, top
    if kind == "battery_below":
        bat = status.get("battery") or {}
        return bat.get("percent"), bat.get("percent")
    return None, None


def _strip_exe(name):
    return name[:-4] if name.endswith(".exe") else name


class Engine(threading.Thread):
    """Checks the rules every TICK seconds. `status_source()` returns agent.collect_status()-shaped data."""

    def __init__(self, status_source, sender=send_to_tablet, clock=time.time, sense=None):
        super().__init__(daemon=True)
        if sense is None:
            from . import pcsense as sense
        self.sense = sense
        self.status_source = status_source
        self.sender = sender
        self.clock = clock
        self.since = {}       # rule id -> when its condition turned true
        self.fired = {}       # rule id -> True while it stays true (fired once)
        self.log = []         # [(time, text)] newest last
        self.lock = threading.Lock()

    def note(self, text):
        with self.lock:
            self.log = (self.log + [(self.clock(), text)])[-30:]

    def check(self, data=None, now_struct=None):
        data = data or load()
        if not data["enabled"]:
            return []
        rules = [r for r in data["rules"] if r.get("enabled", True)]
        if not rules:
            return []
        status = None
        procs = None
        now = self.clock()
        now_struct = now_struct or time.localtime(now)
        sent = []
        for rule in rules:
            kind, limit, hold = rule["when"]["kind"], rule["when"]["value"], rule["when"].get("for", 0)
            if kind == "time":
                hit, shown = time.strftime("%H:%M", now_struct) == limit, limit
            elif kind in ("process_started", "process_stopped"):
                if procs is None:
                    procs = process_names()
                running = limit.lower() in procs or _strip_exe(limit.lower()) in procs
                hit, shown = running if kind == "process_started" else not running, limit
            elif kind == "app_in_front":
                front = self.sense.foreground_app()
                hit, shown = front is not None and front in (limit.lower(), _strip_exe(limit.lower())), limit
            elif kind in ("mic_in_use", "camera_in_use"):
                hit = (self.sense.mic_in_use() if kind == "mic_in_use" else self.sense.camera_in_use()) is True
                shown = "microphone" if kind == "mic_in_use" else "camera"
            elif kind in ("music_playing", "music_stopped"):
                if status is None:
                    status = self.status_source()
                media = status.get("media")
                if media is None:
                    hit, shown = False, ""          # no player information on this PC
                else:
                    playing = media.get("status") == "Playing"
                    hit = playing if kind == "music_playing" else not playing
                    shown = " - ".join(x for x in (media.get("artist"), media.get("title")) if x)
            else:
                if status is None:
                    status = self.status_source()
                measured, shown = measure(kind, status, procs)
                hit = measured is not None and (measured < limit if kind == "battery_below" else measured > limit)
            rid = rule["id"]
            if not hit:
                self.since.pop(rid, None)
                self.fired.pop(rid, None)
                continue
            self.since.setdefault(rid, now)
            if self.fired.get(rid) or now - self.since[rid] < hold:
                continue
            self.fired[rid] = True
            ok, message = self.sender(push_body(rule["then"], shown))
            self.note(f"{rule['name']}: {'sent' if ok else 'not sent: ' + message}")
            sent.append(rid)
        return sent

    def run(self):
        # process_started rules must not fire for programs that were already running at start-up
        time.sleep(TICK)
        while True:
            try:
                self.check()
            except Exception as exc:          # never let the engine die
                self.note(f"rules error: {exc}")
            time.sleep(TICK)


def run_hook(hook_id, secret, body):
    """Called by the agent for POST /hook/<id>/<secret>. Returns (http status, reply)."""
    data = load()
    hook = next((h for h in data["hooks"] if h["id"] == hook_id), None)
    if hook is None or not SECRET_RE.match(str(secret or "")) or not secrets.compare_digest(hook["secret"], str(secret)):
        return 404, {"error": "not found"}
    body = body if isinstance(body, dict) else {}
    ok, message = send_to_tablet(push_body(hook["then"], body.get("value"), body))
    return (200 if ok else 502), {"success": ok, "message": message}


def status_summary(engine=None):
    data = load()
    rules = [r for r in data["rules"] if r.get("enabled", True)]
    last = engine.log[-1] if engine and engine.log else None
    state = "off" if not data["enabled"] or not (rules or data["hooks"]) else "ok"
    summary = f"{len(rules)} rule(s), {len(data['hooks'])} webhook(s)" if state == "ok" else "No rules or webhooks yet." if data["enabled"] else "Rules are paused."
    metrics = [["Last", last[1]]] if last else []
    return {"state": state, "summary": summary, "metrics": metrics, "error": ""}
