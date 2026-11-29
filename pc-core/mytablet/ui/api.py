"""The dashboard's v4 API: panel pages, the tool registry, shortcuts, rules and webhooks, code pairing.

Kept apart from server.py so the action table there stays readable. Everything here is reached
through the same guarded /api/action and /api/* GET routes (session token, Host and Origin checks).
"""

import json
import os
import time

from .. import agent, config, panel_auth, paths, pcshortcuts, pctools, qr, rules, service
from ..actions import ValidationError

PANEL_DIR = paths.repo_path("android", "server", "panel")


def _catalog():
    out = {}
    for name in ("widgets.json", "templates.json", "tools.json"):
        with open(os.path.join(PANEL_DIR, name), encoding="utf-8") as fh:
            out[name.split(".")[0]] = json.load(fh)
    return out


def _reply(ok, message, data=None):
    out = {"success": bool(ok), "message": message, "output": message}
    if data is not None:
        out["data"] = data
    return out


def _hook_view(hook):
    view = dict(hook)
    view["url"] = f"http://{service.lan_address()}:{agent.DEFAULT_PORT}/hook/{hook['id']}/{hook['secret']}"
    return view


def get(app, path, query):
    """GET routes; returns None when the path is not ours."""
    if path == "/api/panel_catalog":
        return _catalog()
    if path == "/api/shortcuts":
        return {"shortcuts": pcshortcuts.load(), "kinds": list(pcshortcuts.KINDS)}
    if path == "/api/rules":
        data = rules.load()
        engine_log = [{"time": t, "text": text} for t, text in (pctools.ENGINE.log if pctools.ENGINE else [])]
        return {"enabled": data["enabled"], "rules": data["rules"], "hooks": [_hook_view(h) for h in data["hooks"]],
                "conditions": list(rules.CONDITIONS), "actions": list(rules.ACTIONS), "levels": list(rules.LEVELS),
                "log": engine_log}
    if path == "/api/pair_status":
        code = agent.pairing_code()
        return {"showing": code is not None, "agent": bool(service.agent_responding()),
                "check": panel_auth.fingerprint(config.token())[:6].upper()}
    if path == "/api/setup":
        return setup_state(app)
    return None


def setup_state(app):
    """What the first-run checklist shows: each step done or not, cheap checks only."""
    from .. import devices
    steps = []
    tablets = app.cache.get("devices", lambda: devices.scan(app.adb), False)
    ours = [d for d in tablets if d.get("ours")]
    steps.append({"id": "connect", "done": bool(tablets), "title": "Connect a tablet",
                  "hint": "USB cable with USB debugging on, or add its Wi-Fi address on the Overview tab."})
    steps.append({"id": "install", "done": bool(ours), "title": "Install the tablet app",
                  "hint": "Settings > Install on tablet (or: tablet install)."})
    steps.append({"id": "service", "done": bool(service.agent_responding()), "title": "Start the PC service",
                  "hint": "Health > PC service > Install / restart. The tablet reads this PC through it."})
    paired = False
    try:
        lk = app.link_for({})
        paired = bool((lk.action("tool_list").get("data") or {}).get("tools"))
    except Exception:            # no tablet, or it does not answer: just not done yet
        paired = False
    steps.append({"id": "pair", "done": paired, "title": "Pair the tablet with this PC",
                  "hint": "Settings > Pair with a code, then type the code on the tablet."})
    steps.append({"id": "pages", "done": paired and bool(config.load_json("ui-state.json", {}).get("pages_opened")),
                  "title": "Make the panel yours", "hint": "Pages: add a template page, move widgets, preview it on the tablet."})
    return {"steps": steps, "done": all(s["done"] for s in steps)}


# --------------------------------------------------------------------------------------------------
def register(app):
    add = app.actions.__setitem__

    def remote(name, keys):
        def run(body, say):
            args = {k: body[k] for k in keys if k in body}
            return _norm(app.link_for(body).action(name, **args))
        return run

    add("layout_get", (remote("layout_get", ()), False))
    add("layout_set", (remote("layout_set", ("layout",)), False))
    add("layout_preview", (remote("layout_preview", ("layout", "seconds", "stop")), False))
    add("layout_template", (remote("layout_template", ("template", "page", "replace", "reset")), False))
    add("panel_push", (remote("panel_push", ("kind", "title", "message", "level", "key", "value", "label", "page", "seconds")), False))

    def pages_opened(body, say):
        state = config.load_json("ui-state.json", {})
        state["pages_opened"] = True
        config.save_json("ui-state.json", state)
        return _reply(True, "ok")
    add("pages_opened", (pages_opened, False))

    # -- tools
    def tool_list(body, say):
        tools = [dict(st, id=tid, title=pctools.spec(tid)["title"], icon=pctools.spec(tid)["icon"], side="pc", available=True)
                 for tid, st in pctools.all_status().items()]
        message = ""
        try:
            reply = app.link_for(body).action("tool_list")
            tools += [t for t in (reply.get("data") or {}).get("tools", []) if t.get("side") != "pc"]
            if not reply.get("success"):
                message = reply.get("message", "")
        except Exception as exc:          # PC tools still work without a tablet
            message = str(exc)
        return _reply(True, message or f"{len(tools)} tools.", {"tools": tools, "tablet_error": message})

    def tool_get(body, say):
        tool_id = _tool_id(body)
        if tool_id in pctools.pc_tools():
            return _reply(True, "Tool.", pctools.describe(tool_id))
        return _norm(app.link_for(body).action("tool_get", tool=tool_id))

    def tool_set(body, say):
        tool_id = _tool_id(body)
        if tool_id in pctools.pc_tools():
            try:
                reply = pctools.set_values(tool_id, body.get("values"))
            except pctools.ToolError as exc:
                return _reply(False, str(exc))
            return _reply(True, reply["message"], reply)
        return _norm(app.link_for(body).action("tool_set", tool=tool_id, values=body.get("values")))

    def tool_action(body, say):
        tool_id = _tool_id(body)
        op = str(body.get("op") or "")
        if tool_id in pctools.pc_tools():
            try:
                ok, message, data = pctools.run_action(tool_id, op, body.get("args"))
            except pctools.ToolError as exc:
                return _reply(False, str(exc))
            return _reply(ok, message, data)
        lk = app.link_for(body)
        if tool_id == "debloat" and op in ("apply", "restore", "speed") and lk.serial and not app.adb.has_root(lk.serial):
            # A tablet without root cannot freeze its own apps; adb from this PC can
            from .. import debloat
            values = ((lk.action("tool_get", tool="debloat").get("data") or {}).get("values") or {})
            keep = {line.strip() for line in str(values.get("keep", "")).splitlines() if line.strip()}
            if op == "restore":
                return _reply(True, debloat.restore(app.adb, lk.serial, say=say))
            if op == "speed":
                return _reply(True, debloat.speed(app.adb, lk.serial, values))
            return _reply(True, debloat.apply(app.adb, lk.serial, keep=keep, say=say, options=values))
        return _norm(lk.action("tool_action", tool=tool_id, op=op, args=body.get("args") or {}))

    add("tool_list", (tool_list, False))
    add("tool_get", (tool_get, False))
    add("tool_set", (tool_set, False))
    add("tool_action", (tool_action, True))       # True: a job (freezing apps over adb takes minutes)

    # -- shortcuts
    def guarded(fn):
        def run(body, say):
            try:
                return fn(body)
            except (pcshortcuts.ShortcutError, rules.RuleError) as exc:
                return _reply(False, str(exc))
        return run

    def shortcut_save(body):
        entry = body.get("entry") or {}
        if body.get("id"):
            return _reply(True, "Shortcut saved.", pcshortcuts.update(str(body["id"]), entry))
        return _reply(True, "Shortcut added.", pcshortcuts.add(entry))

    def shortcut_remove(body):
        pcshortcuts.remove(str(body.get("id") or ""))
        return _reply(True, "Shortcut removed.")

    def shortcut_move(body):
        pcshortcuts.move(str(body.get("id") or ""), 1 if body.get("step", 1) > 0 else -1)
        return _reply(True, "Moved.")

    def shortcut_run(body):
        ok, message = pcshortcuts.run(str(body.get("id") or ""))
        return _reply(ok, message)

    add("shortcut_save", (guarded(shortcut_save), False))
    add("shortcut_remove", (guarded(shortcut_remove), False))
    add("shortcut_move", (guarded(shortcut_move), False))
    add("shortcut_run", (guarded(shortcut_run), False))

    # -- rules and webhooks
    def rule_save(body):
        if body.get("id"):
            return _reply(True, "Rule saved.", rules.replace("rule", str(body["id"]), body.get("rule")))
        return _reply(True, "Rule added.", rules.add_rule(body.get("rule")))

    def hook_save(body):
        if body.get("id"):
            return _reply(True, "Webhook saved.", _hook_view(rules.replace("hook", str(body["id"]), body.get("hook"))))
        return _reply(True, "Webhook added.", _hook_view(rules.add_hook(body.get("hook"))))

    def rule_remove(body):
        rules.remove(str(body.get("id") or ""))
        return _reply(True, "Removed.")

    def rules_enabled(body):
        rules.set_enabled(bool(body.get("on")))
        return _reply(True, "Rules on." if body.get("on") else "Rules paused.")

    def rule_test(body):
        data = rules.load()
        item_id = str(body.get("id") or "")
        item = next((x for x in data["rules"] + data["hooks"] if x["id"] == item_id), None)
        if item is None:
            raise rules.RuleError("not found")
        ok, message = rules.send_to_tablet(rules.push_body(item["then"], "test"))
        return _reply(ok, "Sent to the tablet." if ok else message)

    add("rule_save", (guarded(rule_save), False))
    add("hook_save", (guarded(hook_save), False))
    add("rule_remove", (guarded(rule_remove), False))
    add("rules_enabled", (guarded(rules_enabled), False))
    add("rule_test", (guarded(rule_test), False))

    # -- pairing by code
    def pair_code_start(body, say):
        if not service.agent_responding():
            return _reply(False, "The PC service is not running, so the tablet cannot reach this PC. "
                                 "Start it under Health > PC service.")
        code, seconds = agent.start_pairing()
        address = f"http://{service.lan_address()}:{agent.DEFAULT_PORT}"
        return _reply(True, f"Type {code[:3]} {code[3:]} on the tablet.",
                      {"code": code, "address": address, "seconds": seconds, "expires": time.time() + seconds,
                       "qr": qr.svg(f"mts-pair:{address}#{code}", scale=5),
                       "check": panel_auth.fingerprint(config.token())[:6].upper()})

    def pair_code_stop(body, say):
        agent.stop_pairing()
        return _reply(True, "Pairing code withdrawn.")

    add("pair_code_start", (pair_code_start, False))
    add("pair_code_stop", (pair_code_stop, False))


def _tool_id(body):
    tool_id = body.get("tool")
    if not isinstance(tool_id, str) or not tool_id.replace("_", "").isalnum() or len(tool_id) > 32:
        raise ValidationError("unknown tool")
    return tool_id


def _norm(res):
    message = res.get("message", "") if isinstance(res, dict) else str(res)
    out = {"success": bool(res.get("success")) if isinstance(res, dict) else True, "message": message, "output": message}
    if isinstance(res, dict) and "data" in res:
        out["data"] = res["data"]
    return out
