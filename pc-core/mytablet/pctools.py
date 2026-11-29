"""The PC's half of the tool registry: settings, actions and status for the tools whose home is the PC.

The schema is the same file the tablet uses (android/server/panel/tools.json); entries with
"side": "pc" live here. The tablet forwards GET/POST /api/tool/<id> to the agent, and the PC app and
`tablet tool ...` call the same functions, so one tool behaves the same from all three places.
"""

import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

from . import config, paths

SCHEMA_FILE = paths.repo_path("android", "server", "panel", "tools.json")
VALUES_FILE = "pc-tools.json"
RELEASES_URL = "https://api.github.com/repos/ahmetxdxd/my-old-tablet-server/releases/latest"
# pcagent settings have always lived in agent.json; keep them there
AGENT_KEYS = ("share_processes", "share_media", "allow_power", "allow_kill", "ping_host")
SIZE_RE = re.compile(r"^(\d{3,4}x\d{3,4})?$")
HOST_RE = re.compile(r"^[A-Za-z0-9.\-:]{1,253}$")

_schema_cache = {}
_update_cache = {"time": 0.0, "data": None}
ENGINE = None          # the rules engine, set by the agent


class ToolError(ValueError):
    pass


def schema():
    mtime = os.path.getmtime(SCHEMA_FILE)
    if _schema_cache.get("mtime") != mtime:
        with open(SCHEMA_FILE, encoding="utf-8") as fh:
            tools = json.load(fh)["tools"]
        _schema_cache.update(mtime=mtime, tools={t["id"]: t for t in tools})
    return _schema_cache["tools"]


def pc_tools():
    return {k: v for k, v in schema().items() if v["side"] == "pc"}


def spec(tool_id):
    tool = pc_tools().get(tool_id)
    if tool is None:
        raise ToolError("unknown PC tool")
    return tool


def defaults(tool_id):
    return {f["key"]: f.get("default") for f in spec(tool_id)["fields"]}


def values(tool_id):
    out = defaults(tool_id)
    stored = config.load_json(VALUES_FILE, {}).get(tool_id) or {}
    out.update({k: v for k, v in stored.items() if k in out})
    if tool_id == "pcagent":
        agent = config.agent_settings()
        out.update({k: agent[k] for k in AGENT_KEYS if k in agent})
    if tool_id == "rules":
        from . import rules
        out["enabled"] = rules.load()["enabled"]
    return out


def clean_value(field, value):
    kind = field["type"]
    if kind == "bool":
        if not isinstance(value, bool):
            raise ToolError(f"{field['label']}: on or off")
        return value
    if kind == "int":
        try:
            number = int(value)
        except (TypeError, ValueError):
            raise ToolError(f"{field['label']}: a whole number")
        return max(field.get("min", number), min(field.get("max", number), number))
    if kind == "select":
        if value not in field["values"]:
            raise ToolError(f"{field['label']}: one of {', '.join(field['values'])}")
        return value
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", str(value if value is not None else ""))
    return text[:2000 if kind == "textarea" else 300].strip()


def set_values(tool_id, updates):
    tool = spec(tool_id)
    if not isinstance(updates, dict):
        raise ToolError("values must be an object")
    fields = {f["key"]: f for f in tool["fields"]}
    clean = {}
    for key, value in updates.items():
        if key not in fields:
            continue
        if fields[key].get("locked"):
            continue
        clean[key] = clean_value(fields[key], value)
    if tool_id == "secondscreen" and not SIZE_RE.match(clean.get("size", "")):
        raise ToolError("Resolution looks like 1280x800, or leave it empty")
    if tool_id == "pcagent":
        if "ping_host" in clean and clean["ping_host"] and not HOST_RE.match(clean["ping_host"]):
            raise ToolError("Ping target: a host name or an address")
        for key in AGENT_KEYS:
            if key in clean:
                config.set_agent_setting(key, clean.pop(key))
    if tool_id == "rules" and "enabled" in clean:
        from . import rules
        rules.set_enabled(clean.pop("enabled"))
    if clean:
        data = config.load_json(VALUES_FILE, {})
        data.setdefault(tool_id, {}).update(clean)
        config.save_json(VALUES_FILE, data)
    return {"success": True, "message": f"{tool['title']}: saved.", "values": values(tool_id)}


# --------------------------------------------------------------------------------------------------
# Actions
# --------------------------------------------------------------------------------------------------
def _launch(*args):
    """Runs a `tablet ...` command in the background (the same thing the terminal would do)."""
    argv = [sys.executable, paths.LAUNCHER] + list(args)
    kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if os.name == "nt":
        kwargs["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(argv, **kwargs)


def check_update(force=False):
    if not force and time.time() - _update_cache["time"] < 6 * 3600 and _update_cache["data"]:
        return _update_cache["data"]
    current = installed_version()
    try:
        req = urllib.request.Request(RELEASES_URL, headers={"User-Agent": "my-tablet-server", "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            latest = str(json.loads(resp.read().decode()).get("tag_name", "")).lstrip("v")
    except urllib.error.HTTPError as exc:
        data = ({"current": current, "latest": None, "newer": False, "error": ""} if exc.code == 404      # no release yet
                else {"current": current, "latest": None, "error": f"GitHub answered {exc.code}; try again later."})
    except (OSError, ValueError) as exc:
        data = {"current": current, "latest": None, "error": f"Could not reach GitHub ({type(exc).__name__})."}
    else:
        data = {"current": current, "latest": latest, "newer": _newer(latest, current), "error": ""}
    _update_cache.update(time=time.time(), data=data)
    return data


def _newer(a, b):
    def parts(v):
        return [int(x) for x in re.findall(r"\d+", v or "")[:3]] or [0]
    return parts(a) > parts(b)


def installed_version():
    try:
        with open(paths.repo_path("VERSION"), encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return "?"


def run_action(tool_id, action_id, args=None):
    """Returns (ok, message, data)."""
    tool = spec(tool_id)
    if action_id not in [a["id"] for a in tool["actions"]]:
        raise ToolError(f"{tool['title']} has no action {action_id!r}")
    if tool_id == "speakers":
        from . import speakers
        ok, message = speakers.agent_action(action_id)
        return ok, message, None
    if tool_id == "secondscreen":
        if action_id == "stop":
            from . import screen
            ok, message = screen.agent_stop()
            return ok, message, None
        v = values("secondscreen")
        argv = ["second-screen", "start"] + (["--position", v["position"]] if v.get("position") else [])
        if v.get("transport") in ("usb", "wifi"):
            argv = ["second-screen", v["transport"]] + argv[2:]
        _launch(*argv)
        return True, "Starting the second screen…", None
    if tool_id == "pcagent":
        if action_id == "rotate":
            config.rotate_token()
            return True, "New pairing token made. Pair the tablet again (tablet pair).", None
        from . import service
        port = int(os.environ.get("PC_AGENT_PORT", 5056))
        text = service.firewall_text(port, service.lan_address())
        return True, "Run this once as administrator:\n" + text, {"report": text}
    if tool_id == "updates":
        data = check_update(force=True)
        if data["error"]:
            return False, data["error"], None
        if data.get("newer"):
            return True, f"Version {data['latest']} is out (you have {data['current']}). Run: tablet update", None
        return True, f"You have the latest version ({data['current']}).", None
    raise ToolError("no actions")


# --------------------------------------------------------------------------------------------------
# Status: {state: ok|off|warn|error, summary, metrics: [[label, value]], error}
# --------------------------------------------------------------------------------------------------
def _st(state, summary, metrics=None, error=""):
    return {"state": state, "summary": summary, "metrics": metrics or [], "error": error}


def status(tool_id):
    try:
        return STATUS[tool_id]()
    except Exception as exc:        # a broken probe must not break the whole list
        return _st("error", "Status unavailable.", error=f"{type(exc).__name__}: {str(exc)[:120]}")


def _status_speakers():
    from . import speakers
    on = speakers.is_running()
    return _st("ok" if on else "off", "Playing the PC's sound on the tablet." if on else "Stopped.", [["Mode", values("speakers")["mode"]]])


def _status_secondscreen():
    if os.name == "nt":
        return _st("off", "The second screen needs Linux with KDE on the PC.")
    from . import screen
    text = screen.status()
    on = "ACTIVE" in text
    return _st("ok" if on else "off", text.replace("Second screen: ", "").capitalize())


def _status_pcagent():
    v = values("pcagent")
    allowed = [name for name, key in (("power", "allow_power"), ("end processes", "allow_kill")) if v.get(key)]
    return _st("ok", "Sharing status with the tablet.", [["Allowed", ", ".join(allowed) or "status and media only"],
                                                         ["Ping", v.get("ping_host") or "-"]])


def _status_shortcuts():
    from . import pcshortcuts
    count = len(pcshortcuts.load())
    return _st("ok" if count else "off", f"{count} shortcut(s)." if count else "No shortcuts yet. Add them in the PC app.")


def _status_rules():
    from . import rules
    return rules.status_summary(ENGINE)


def _status_updates():
    data = _update_cache["data"]
    if not data:
        threading.Thread(target=check_update, daemon=True).start() if values("updates").get("auto_check") else None
        return _st("off", f"Version {installed_version()}.")
    if data["error"]:
        return _st("warn", f"Version {data['current']}.", error=data["error"])
    if data.get("newer"):
        return _st("warn", f"Version {data['latest']} is out. Run: tablet update", [["Installed", data["current"]]])
    return _st("ok", f"Up to date ({data['current']}).")


STATUS = {"speakers": _status_speakers, "secondscreen": _status_secondscreen, "pcagent": _status_pcagent,
          "shortcuts": _status_shortcuts, "rules": _status_rules, "updates": _status_updates}


def all_status():
    return {tool_id: status(tool_id) for tool_id in pc_tools()}


def describe(tool_id):
    return {"tool": spec(tool_id), "values": values(tool_id), "status": status(tool_id)}
