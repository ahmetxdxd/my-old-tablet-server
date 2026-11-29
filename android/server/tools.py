"""Every tool's settings, actions and status, declared once in panel/tools.json.

The tablet sheet, the PC's Settings > Tools page and `tablet tool ...` on the PC all read and write
through here (the PC through the signed remote actions tool_get / tool_set / tool_action), so a setting
means the same thing everywhere. Tools whose home is the PC ("side": "pc") are forwarded to the PC agent.

Values live in config["tools"][tool_id]; where an older setting already existed (the Jarvis key, the
weather place, the microphone switch...) the tool reads and writes that one, so nothing is stored twice.
"""

import json
import os
import re
import time

import config
import notify
import root
from common import ActionError, NeedsRoot, ValidationError
from config import load_config, save_config

HERE = os.path.dirname(os.path.abspath(__file__))
SCHEMA_PATH = os.path.join(HERE, "panel", "tools.json")
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
TEXT_MAX, TEXTAREA_MAX, SECRET_MAX = 300, 4000, 400
_schema = {}


# --------------------------------------------------------------------------------------
# Schema
# --------------------------------------------------------------------------------------
def schema():
    if not _schema:
        with open(SCHEMA_PATH, encoding="utf-8") as fh:
            _schema.update({t["id"]: t for t in json.load(fh)["tools"]})
    return _schema


def spec(tool_id):
    tool = schema().get(tool_id) if isinstance(tool_id, str) else None
    if tool is None:
        raise ValidationError(f"unknown tool: {tool_id}")
    return tool


def clean_value(field, value):
    """Validates one incoming value. Raises ValidationError naming the field."""
    kind, label = field["type"], field.get("label", field["key"])
    if kind == "bool":
        if not isinstance(value, bool):
            raise ValidationError(f"{label}: must be on or off")
        return value
    if kind == "int":
        if isinstance(value, bool):
            raise ValidationError(f"{label}: must be a whole number")
        try:
            number = int(str(value).strip())
        except (TypeError, ValueError):
            raise ValidationError(f"{label}: must be a whole number")
        low, high = field.get("min", -10 ** 9), field.get("max", 10 ** 9)
        if not low <= number <= high:
            raise ValidationError(f"{label}: must be between {low} and {high}")
        return number
    if kind == "select":
        if value not in field["values"]:
            raise ValidationError(f"{label}: must be one of {', '.join(field['values'])}")
        return value
    if kind == "multi":
        if not isinstance(value, list) or any(v not in field["values"] for v in value):
            raise ValidationError(f"{label}: pick from {', '.join(field['values'])}")
        return [v for v in field["values"] if v in value]
    if kind == "time":
        if not isinstance(value, str) or not TIME_RE.match(value.strip()):
            raise ValidationError(f"{label}: must look like 07:30")
        return value.strip()
    if kind in ("text", "secret", "textarea"):
        if not isinstance(value, str):
            raise ValidationError(f"{label}: must be text")
        limit = TEXTAREA_MAX if kind == "textarea" else SECRET_MAX if kind == "secret" else TEXT_MAX
        text = value if kind == "textarea" else value.strip()
        if len(text) > limit or re.search(r"[\x00-\x08\x0b-\x1f\x7f]" if kind == "textarea" else r"[\x00-\x1f\x7f]", text):
            raise ValidationError(f"{label}: too long or contains control characters")
        return text
    raise ValidationError(f"{label}: unsupported field type {kind}")


def defaults(tool_id):
    return {f["key"]: f.get("default", "" if f["type"] != "bool" else False) for f in spec(tool_id)["fields"]
            if f["type"] != "secret"}


# --------------------------------------------------------------------------------------
# Values: stored ones plus the settings older versions kept elsewhere
# --------------------------------------------------------------------------------------
def _stored(tool_id):
    return dict(load_config().get("tools", {}).get(tool_id, {}))


def _store(tool_id, values):
    cfg = load_config()
    cfg.setdefault("tools", {})[tool_id] = values
    save_config(cfg)


# Settings written to their historic place by _apply(), never into config["tools"]
BOUND_KEYS = {"hermes": {"provider", "url", "api_key", "autostart"}, "jarvis": {"mic", "sensitivity"},
              "weather": {"city"}}


def _bound_values(tool_id):
    """Settings that live in their historic places."""
    cfg = load_config()
    if tool_id == "hermes":
        import jarvis
        env = jarvis.read_env()
        provider = env.get("JARVIS_PROVIDER", "")
        return {"provider": provider if provider in ("groq", "openai", "nous", "custom") else "groq",
                "url": env.get("JARVIS_API_URL", "") if provider == "custom" else "",
                "api_key": env.get("JARVIS_API_KEY", ""), "autostart": cfg.get("gateway_autostart", True)}
    if tool_id == "jarvis":
        return {"mic": bool(cfg.get("mic_enabled")), "sensitivity": int(round(float(cfg.get("wake_sensitivity", 1.0)) * 100))}
    if tool_id == "weather":
        return {"city": (cfg.get("location") or {}).get("name", "")}
    if tool_id == "pairing" and cfg.get("pc_url"):
        return {"pc_url": cfg["pc_url"]}
    return {}


def values(tool_id, reveal=False):
    """The tool's settings with defaults filled in. Secrets are blanked unless `reveal` (server-side use)."""
    tool = spec(tool_id)
    out = defaults(tool_id)
    secrets = {f["key"] for f in tool["fields"] if f["type"] == "secret"}
    out.update({k: v for k, v in _stored(tool_id).items() if k in out or k in secrets or reveal})
    out.update(_bound_values(tool_id))
    for field in tool["fields"]:
        if field["type"] == "secret":
            secret = out.get(field["key"], "")
            if not reveal:
                out[field["key"]] = ""
                out[field["key"] + "_set"] = bool(secret)
    return out


def describe(tool_id):
    """What a settings panel needs: the schema, the values and whether this tablet can use it."""
    tool = spec(tool_id)
    if tool["side"] == "pc":
        return _pc_tool("GET", tool_id)
    return {"tool": tool, "values": values(tool_id), "root": root.available(), "status": status(tool_id)}


def set_values(tool_id, updates):
    tool = spec(tool_id)
    if not isinstance(updates, dict):
        raise ValidationError("values must be an object")
    if tool["side"] == "pc":
        return _pc_tool("POST", tool_id, {"values": updates})
    fields = {f["key"]: f for f in tool["fields"]}
    clean = {}
    for key, value in updates.items():
        field = fields.get(key)
        if field is None:
            continue
        if field.get("locked"):
            if value != field.get("default"):
                raise ValidationError(f"{field['label']}: this safety setting cannot be changed")
            continue
        if field["type"] == "secret" and value in ("", None):
            continue          # blank secret: keep the stored one
        if (field.get("root") or tool.get("root")) and not root.available():
            raise NeedsRoot()
        clean[key] = clean_value(field, value)
    _apply(tool_id, clean)
    stored = _stored(tool_id)
    stored.update({k: v for k, v in clean.items() if k not in BOUND_KEYS.get(tool_id, ())})
    _store(tool_id, stored)
    import hub
    hub.forget("tools")
    return {"success": True, "message": "Saved.", "values": values(tool_id)}


def _apply(tool_id, clean):
    """Side effects of a change, before it is stored. Raises ActionError to refuse it."""
    cfg = load_config()
    if tool_id == "hermes":
        import jarvis
        if "provider" in clean or "api_key" in clean or "url" in clean:
            current = values("hermes", reveal=True)
            key = clean.get("api_key") or current.get("api_key")
            if key:
                try:
                    jarvis.set_provider(clean.get("provider", current["provider"]), key,
                                        clean.get("url", current.get("url", "")))
                except ValueError as exc:
                    raise ActionError(str(exc))
            elif "api_key" not in clean:
                raise ActionError("Enter the API key too.")
        if "autostart" in clean:
            config.update_config(gateway_autostart=clean["autostart"])
    elif tool_id == "jarvis":
        import assistant
        if "mic" in clean and clean["mic"] != bool(cfg.get("mic_enabled")):
            assistant.jarvis_action({"action": "mic_on" if clean["mic"] else "mic_off"})
        if "sensitivity" in clean:
            config.update_config(wake_sensitivity=clean["sensitivity"] / 100.0)
    elif tool_id == "weather":
        import weather
        if clean.get("city"):
            try:
                config.update_config(location=weather.geocode(clean["city"][:80]))
            except (OSError, ValueError, KeyError) as exc:
                raise ActionError(f"Could not look the city up ({type(exc).__name__}).")
            weather.forget_place()
        import hub
        hub.forget("weather")
    elif tool_id == "system":
        from features import audio, system
        if "brightness" in clean:
            system.brightness({"level": clean["brightness"]})
        if "volume" in clean:
            audio.volume({"level": clean["volume"]})
        if "adb_wifi" in clean:
            system.adb_tcp({"enable": clean["adb_wifi"]})
    elif tool_id == "screensaver":
        from features import screensaver
        for option in ("clock", "battery", "date"):
            if option in clean:
                try:
                    screensaver.option({"name": option, "value": "on" if clean[option] else "off"})
                except ActionError:
                    pass     # older app builds know fewer overlay switches
    elif tool_id == "linux" and clean.get("ssh_key"):
        import linux
        linux.valid_key(clean["ssh_key"].strip())
        if linux.installed():
            linux.add_key_and_harden(clean["ssh_key"].strip())
        clean["ssh_key"] = ""   # installed, not kept
    elif tool_id == "alarm" and "alarms" in clean:
        import scheduler
        lines = [line for line in clean["alarms"].splitlines() if line.strip()]
        if len(scheduler.parse_alarms(clean["alarms"])) != len(lines):
            raise ActionError("Each alarm line looks like 07:30 weekdays (or daily, weekend, mon,wed,fri).")
    elif tool_id == "radio" and "stations" in clean:
        bad = [line for line in clean["stations"].splitlines() if line.strip() and not parse_station(line)]
        if bad:
            raise ActionError(f"Station lines look like Name=https://stream... (not: {bad[0][:40]})")
    elif tool_id == "battery":
        low = clean.get("low", values("battery").get("low"))
        high = clean.get("high", values("battery").get("high"))
        if low >= high - 5:
            raise ActionError("Keep at least 5 % between the two battery levels.")


# --------------------------------------------------------------------------------------
# Actions
# --------------------------------------------------------------------------------------
def run_action(tool_id, action_id, args=None):
    """Returns (ok, message, data)."""
    tool = spec(tool_id)
    args = args if isinstance(args, dict) else {}
    action = next((a for a in tool["actions"] if a["id"] == action_id), None)
    if action is None:
        raise ValidationError(f"{tool['title']} has no action {action_id!r}")
    if tool["side"] == "pc":
        reply = _pc_tool("POST", tool_id, {"action": action_id, "args": args})
        return bool(reply.get("success")), reply.get("message", ""), reply.get("data")
    if (action.get("root") or tool.get("root")) and not root.available():
        raise NeedsRoot()
    handler = ACTION_HANDLERS.get(tool_id)
    result = handler(action_id, args)
    import hub
    hub.forget("tools")
    if isinstance(result, str):
        return True, result, None
    if len(result) == 2:
        return bool(result[0]), str(result[1]), None
    return bool(result[0]), str(result[1]), result[2]


def _dispatch(body):
    import actions
    return actions.dispatch(body)


def _hermes_action(action_id, _args):
    import appstore
    import jarvis
    if action_id == "install":
        appstore.start_store_install("hermes")
        return "Installing Hermes in the background."
    if action_id == "start":
        config.update_config(gateway_autostart=True)
        return jarvis.gateway_start()
    if action_id == "stop":
        config.update_config(gateway_autostart=False)
        return jarvis.gateway_stop()
    if action_id == "restart":
        jarvis.gateway_stop()
        time.sleep(1)
        return jarvis.gateway_start()
    if action_id == "doctor":
        return True, "Doctor finished.", {"report": jarvis.hermes_report("doctor")}
    report = ""
    try:
        with open(jarvis.GATEWAY_LOG, encoding="utf-8", errors="replace") as fh:
            report = fh.read()[-6000:]
    except OSError:
        report = "(no log yet)"
    return True, "Gateway log.", {"report": report}


def _mail_action(action_id, _args):
    import hermes_tools
    data = hermes_tools.MAIL.check()
    if data.get("error"):
        return False, data["error"]
    if action_id == "test":
        return True, f"Logged in. {data['unread']} unread."
    return True, f"{data['unread']} unread.", data


def _tasks_action(action_id, args):
    import hermes_tools
    if action_id == "add":
        return hermes_tools.task_action("add", args)
    return True, "Reloaded.", {"jobs": hermes_tools.list_jobs()}


def _jarvis_action(action_id, _args):
    import assistant
    import jarvis
    if action_id == "enroll":
        return assistant.jarvis_action({"action": "enroll_start"})
    if action_id == "clear":
        jarvis.clear_history()
        return "Conversation cleared."
    return True, "Offline commands.", {"report": OFFLINE_COMMANDS}


OFFLINE_COMMANDS = ("These work without the internet:\n"
                    "  what time is it / what's the date\n  weather\n  volume 40 / louder / quieter\n"
                    "  screen off\n  radio on / radio jazz / radio off\n  status / battery")


def _linux_action(action_id, _args):
    return _dispatch({"action": "linux", "op": action_id})


def _modes_action(action_id, _args):
    return _dispatch({"action": "mode", "mode": action_id})


def _radio_action(action_id, _args):
    import scheduler
    if action_id == "stop":
        return _dispatch({"action": "radio", "genre": "stop"})
    station = values("radio").get("default") or "lofi"
    result = play_station(station)
    scheduler.radio_started()
    return result


def _alarm_action(action_id, _args):
    import scheduler
    if action_id == "test":
        scheduler.ring("Test alarm")
        return "Ringing. Stop it on the tablet or with: tablet tool alarm stop"
    if action_id == "snooze":
        return scheduler.snooze()
    scheduler.stop_ringing()
    return "Alarm stopped."


def _screensaver_action(action_id, _args):
    if action_id == "stop":
        return _dispatch({"action": "screensaver_stop"})
    cfg = values("screensaver")
    body = {"action": "screensaver"}
    if cfg.get("path"):
        body["path"] = cfg["path"]
    else:
        body["kind"] = cfg.get("kind") or "art"
    return _dispatch(body)


def _cctv_action(action_id, _args):
    body = {"action": "cctv", "op": action_id}
    if action_id == "start":
        cfg = values("cctv")
        body.update(max_gb=cfg["max_gb"], seg_min=cfg["seg_min"])
    return _dispatch(body)


def _player_action(action_id, _args):
    if action_id == "update":
        import appstore
        appstore.start_store_install("yt-dlp")
        return "Updating yt-dlp in the background."
    for body in ({"action": "yt_stop"}, {"action": "watch_stop"}):
        try:
            _dispatch(body)
        except ActionError:
            pass
    return "Stopped."


def _store_action(_action_id, _args):
    import hub
    hub.forget("store")
    return "Reloaded."


def _debloat_action(action_id, _args):
    """With root the tablet does it; without root the paired PC does it over USB (adb can freeze apps)."""
    from features import debloat
    if action_id in ("home_on", "home_off"):
        return _dispatch({"action": "home_app", "op": action_id[5:]})
    if action_id in ("apply", "restore", "speed") and not root.available():
        if not config.load_config().get("token"):
            raise ActionError("Without root the PC freezes apps over USB: pair the tablet with the PC, or run on the PC: "
                              "tablet debloat")
        import pclink
        reply = pclink.PC.request("POST", "/api/action", {"action": "tablet_debloat", "op": action_id,
                                                           "options": debloat.options(),
                                                           "home": bool((debloat.home_state() or {}).get("default")),
                                                           "keep": sorted(debloat.kept())})
        if not reply.get("online"):
            raise ActionError("The PC is not reachable. Connect the tablet over USB and run on the PC: tablet debloat")
        data = reply.get("data") or {}
        if reply.get("error") or data.get("success") is False:
            raise ActionError(reply.get("error") or data.get("message") or "The PC refused.")
        return data.get("message") or "The PC is on it."
    return _dispatch({"action": "debloat", "op": action_id})


def _battery_action(action_id, _args):
    return _dispatch({"action": "charging", "enable": action_id == "resume"})


def _system_action(action_id, _args):
    return _dispatch({"action": {"screen_off": "screen_off", "logs": "logs", "reboot": "reboot"}[action_id]})


def _weather_action(_action_id, _args):
    import hub
    import weather
    weather.forget_place()
    hub.forget("weather")
    return True, "Updated.", hub.get("weather", fresh=True)


def _ha_action(_action_id, _args):
    import homeassistant
    return homeassistant.test()


def _pairing_action(action_id, args):
    import pclink
    if action_id == "scan":
        found = pclink.PC.scan()
        if not found:
            return False, "No PC agent found on this network. Is `tablet pc-agent` running on the PC?"
        if not values("pairing").get("pc_url"):
            _store("pairing", dict(_stored("pairing"), pc_url=found[0]["url"]))
        return True, "Found: " + ", ".join(f"{f['hostname']} ({f['url']})" for f in found), {"found": found}
    if action_id == "pair":
        code = str(args.get("code") or _stored("pairing").get("code") or "").strip()
        url = str(args.get("pc_url") or load_config().get("pc_url") or _stored("pairing").get("pc_url") or "").strip()
        return pclink.pair_with_code(url, code)
    if action_id == "wake":
        return pclink.wake_pc()
    cfg = load_config()
    for key in ("pc_url", "token", "pc_mac", "pc_name"):
        cfg.pop(key, None)
    save_config(cfg)
    return "This tablet forgot its PC."


ACTION_HANDLERS = {
    "hermes": _hermes_action, "mail": _mail_action, "tasks": _tasks_action, "jarvis": _jarvis_action,
    "linux": _linux_action, "modes": _modes_action, "radio": _radio_action, "alarm": _alarm_action,
    "screensaver": _screensaver_action, "cctv": _cctv_action, "player": _player_action, "store": _store_action,
    "debloat": _debloat_action, "battery": _battery_action, "system": _system_action, "weather": _weather_action,
    "homeassistant": _ha_action, "pairing": _pairing_action,
}


# --------------------------------------------------------------------------------------
# Radio stations: the built-in ones plus the owner's
# --------------------------------------------------------------------------------------
def parse_station(line):
    name, sep, url = line.partition("=")
    name, url = name.strip(), url.strip()
    if not sep or not name or len(name) > 40 or not re.match(r"^https?://\S{3,500}$", url):
        return None
    return name, url


def radio_stations():
    from features import audio
    stations = [{"id": key, "name": name, "url": url} for key, (url, name) in sorted(audio.RADIO_PRESETS.items())]
    for line in str(values("radio").get("stations") or "").splitlines():
        parsed = parse_station(line)
        if parsed:
            stations.append({"id": "own:" + parsed[0], "name": parsed[0], "url": parsed[1]})
    import scheduler
    return {"stations": stations, "default": values("radio").get("default"), "sleep_at": scheduler.sleep_timer()}


def play_station(station):
    """A built-in genre, one of the owner's station names or a stream address."""
    import scheduler
    own = {s["name"].lower(): s["url"] for s in radio_stations()["stations"] if s["id"].startswith("own:")}
    key = str(station or "").strip()
    if key.startswith("own:"):
        key = key[4:]
    if key.lower() in own:
        body = {"action": "radio", "url": own[key.lower()]}
    elif re.match(r"^https?://", key):
        body = {"action": "radio", "url": key}
    else:
        body = {"action": "radio", "genre": key or "lofi"}
    result = _dispatch(body)
    scheduler.radio_started()
    return result


# --------------------------------------------------------------------------------------
# Status: what each tool's widget shows
# --------------------------------------------------------------------------------------
def _st(state, summary, metrics=None, error=""):
    return {"state": state, "summary": summary, "metrics": metrics or [], "error": error}


def _safe_status(tool_id):
    try:
        return STATUS[tool_id]()
    except Exception as exc:    # a broken probe must show as an error, not break the list
        return _st("error", "Could not read the status.", error=f"{type(exc).__name__}: {str(exc)[:160]}")


def _status_hermes():
    import hermes_tools
    info = hermes_tools.overview()
    st = info["status"]
    if not st["installed"]:
        return _st("off", "Not installed. Install it from the Store.")
    metrics = [["Model", st.get("model") or "-"], ["Tasks", str(len(info["jobs"]))]]
    if info.get("memory_mb"):
        metrics.append(["Memory", f"{info['memory_mb']} MB"])
    if info.get("last"):
        metrics.append(["Last task", f"{info['last']['name'][:30]}: {info['last']['status'] or 'done'}"])
    if not st["ready"]:
        return _st("warn", "Installed, but needs an AI service and key.", metrics)
    if not st["gateway"]:
        return _st("off", "Stopped.", metrics)
    return _st("ok" if st["gateway_ready"] else "warn", "Running." if st["gateway_ready"] else "Starting…", metrics)


def _status_mail():
    import hermes_tools
    cfg = values("mail")
    if not cfg.get("enabled"):
        return _st("off", "Mail checking is off.")
    data = hermes_tools.MAIL.data
    if data.get("error"):
        return _st("error", "Mail check failed.", error=data["error"])
    checked = time.strftime("%H:%M", time.localtime(data["checked"])) if data.get("checked") else "not yet"
    return _st("ok", f"{data.get('unread', 0)} unread.", [["Last check", checked]])


def _status_tasks():
    import hermes_tools
    jobs = hermes_tools.list_jobs()
    failed = [j for j in jobs if j["status"] in ("error", "failed")]
    upcoming = sorted((j for j in jobs if j["enabled"] and j["next"]), key=lambda j: j["next"])
    metrics = [["Tasks", str(len(jobs))], ["Failed", str(len(failed))]]
    if upcoming:
        metrics.append(["Next", time.strftime("%a %H:%M", time.localtime(upcoming[0]["next"])) + " " + upcoming[0]["name"][:24]])
    return _st("error" if failed else "ok" if jobs else "off", f"{len(jobs)} scheduled." if jobs else "No tasks yet.",
               metrics, failed[0]["error"] if failed else "")


def _status_jarvis():
    import assistant
    state = assistant.jarvis_state()
    voice = state["voice"]
    metrics = [["Microphone", "on" if voice.get("state") not in ("off", None) else "off"],
               ["AI service", state.get("provider") or "none"]]
    history = [h for h in state.get("history", []) if h.get("role") == "user"]
    if history:
        metrics.append(["Last command", history[-1].get("text", "")[:40]])
    if not state.get("has_key"):
        return _st("warn", "Local commands only: add an AI key.", metrics)
    return _st("ok", "Ready.", metrics)


def _status_linux():
    import linux
    info = linux.info()
    metrics = [["Kind", "chroot (root)" if info.get("mode") == "chroot" else "proot (no root)"]]
    if not info["installed"]:
        return _st("off", "Not installed.", metrics)
    metrics.append(["SSH port", str(info.get("port", ""))])
    if info.get("password"):
        metrics.append(["SSH password (root)", info["password"]])
    if info.get("mode") == "proot" and not info.get("packages"):
        return _st("warn", "Installed without the SSH server: run Install again with Wi-Fi or the PC.", metrics)
    return _st("ok" if info["running"] else "off", "Running." if info["running"] else "Installed, stopped.", metrics)


def _status_modes():
    from features import modes
    mode = modes.current_mode() or "android"
    return _st("ok", {"linux": "Server mode", "hybrid": "Hybrid mode", "android": "Android mode"}.get(mode, mode),
               [["Schedule", "on" if values("modes").get("schedule") else "off"]])


def _status_radio():
    import remote
    import scheduler
    playing = remote.audio_state()
    metrics = [["Player", playing]]
    if scheduler.sleep_timer():
        metrics.append(["Sleep at", time.strftime("%H:%M", time.localtime(scheduler.sleep_timer()))])
    return _st("ok" if playing.startswith("playing") else "off", "Playing." if playing.startswith("playing") else "Stopped.", metrics)


def _status_alarm():
    import scheduler
    info = scheduler.alarm_overview()
    if info["ringing"]:
        return _st("warn", "Ringing!")
    if info["snoozed_until"]:
        import datetime
        again = datetime.datetime.fromtimestamp(info["snoozed_until"]).strftime("%H:%M")
        return _st("warn", f"Snoozed, rings again at {again}.")
    if not info["alarms"]:
        return _st("off", "No alarms set.")
    return _st("ok", f"Next: {info['next']}" if info["next"] else "No alarm this week.",
               [["Alarms", str(len(info["alarms"]))]])


def _status_screensaver():
    from features import screensaver
    st = screensaver.state()
    return _st("ok" if st["on"] else "off", "Showing " + os.path.basename(st["path"] or "a video") if st["on"] else "Off.")


def _status_cctv():
    from features import cctv
    ok, message, data = cctv.status()
    quota = values("cctv")["max_gb"] * 1024
    metrics = [["Files", str(data["files"])], ["Storage", f"{data['used_mb']} / {quota} MB"]]
    if not ok:
        return _st("error", "The camera service did not answer.", metrics, message)
    return _st("ok" if data["recording"] else "off", "Recording." if data["recording"] else "Stopped.", metrics)


def _status_player():
    from features import media
    where, _base = media.ytdlp_command()
    return _st("ok" if where else "warn", "Ready." if where else "yt-dlp missing: install it from the Store.",
               [["yt-dlp", where or "not installed"]])


def _status_store():
    import appstore
    listing = appstore.store_listing()
    items = listing.get("items", [])
    installed = [i for i in items if i.get("installed")]
    job = appstore.STORE_JOB.snapshot()
    if job["running"]:
        return _st("warn", job["message"] or "Installing…")
    return _st("ok", f"{len(installed)} of {len(items)} installed.", error="" if job["ok"] is not False else job["message"])


def _status_debloat():
    from features import debloat
    frozen = debloat.frozen_count()
    opts = debloat.options()
    summary = (f"{frozen} apps frozen." if frozen else "Nothing frozen.") + f" Animations: {opts['animations']}."
    if not root.available():    # the PC freezes apps over adb instead
        summary += " Without root the PC applies it over USB."
    return _st("ok" if frozen else "off", summary,
               metrics=[["Frozen apps", str(frozen)], ["Groups chosen", f"{len(opts['groups'])} of {len(debloat.groups())}"],
                        ["Home screen", "Panel" if (debloat.home_state() or {}).get("default") else "Android"],
                        ["Animations", opts["animations"]], ["Screen timeout", opts["screen_timeout"]]])


def _status_battery():
    import scheduler
    import status as status_mod
    percent, state, _temp = status_mod._battery()
    cfg = values("battery")
    metrics = [["Battery", f"{percent} %" if percent is not None else "?"], ["State", state or "?"],
               ["Range", f"{cfg['low']}–{cfg['high']} %"]]
    if not root.available():
        return _st("off", "Needs a rooted tablet.", metrics)
    if not cfg.get("enabled"):
        return _st("off", "Guard is off.", metrics)
    return _st("ok", "Guarding: " + {"pause": "charging paused", "charge": "charging"}.get(scheduler.battery_guard_state(), "watching"), metrics)


def _status_system():
    import hub
    data = hub.get("tablet")
    bat = (data.get("battery") or {}).get("percent")
    mem = data.get("memory") or {}
    metrics = [["Battery", f"{bat} %" if bat is not None else "?"],
               ["Temperature", f"{data.get('temp_c')} °C" if data.get("temp_c") is not None else "?"],
               ["Memory", f"{round(mem.get('used', 0) / 1048576)} / {round(mem.get('total', 0) / 1048576)} MB"],
               ["Wi-Fi", data.get("ip") or "offline"]]
    return _st("ok", data.get("model") or "Tablet", metrics)


def _status_weather():
    import hub
    data = hub.get("weather")
    if data.get("error"):
        return _st("warn", data["error"])
    cur = data.get("current") or {}
    return _st("ok", f"{data.get('place')}: {cur.get('temp')}° {cur.get('label', '')}")


def _status_ha():
    cfg = values("homeassistant", reveal=True)
    if not cfg.get("token"):
        return _st("off", "Not set up.")
    return _st("ok", cfg.get("url", ""))


def _status_pairing():
    cfg = load_config()
    if not cfg.get("token") or not cfg.get("pc_url"):
        return _st("off", "No PC paired.")
    import pclink
    online = time.time() - pclink.PC.last_ok < 30
    return _st("ok" if online else "warn", (cfg.get("pc_name") or cfg["pc_url"]) + (": online" if online else ": not reachable"),
               [["Address", cfg["pc_url"]], ["Wake-on-LAN", "ready" if cfg.get("pc_mac") else "unknown MAC"]])


def _status_pc_side(tool_id):
    def probe():
        reply = _pc_tool("GET", tool_id)
        if reply.get("status"):
            return reply["status"]
        return _st("off", reply.get("error") or "PC not connected.")
    return probe


STATUS = {
    "hermes": _status_hermes, "mail": _status_mail, "tasks": _status_tasks, "jarvis": _status_jarvis,
    "linux": _status_linux, "modes": _status_modes, "radio": _status_radio, "alarm": _status_alarm,
    "screensaver": _status_screensaver, "cctv": _status_cctv, "player": _status_player, "store": _status_store,
    "debloat": _status_debloat, "battery": _status_battery, "system": _status_system, "weather": _status_weather,
    "homeassistant": _status_ha, "pairing": _status_pairing,
}


def status(tool_id):
    tool = spec(tool_id)
    if tool["side"] == "pc":
        return _status_pc_side(tool_id)()
    return _safe_status(tool_id)


_pc_status_cache = {"time": 0.0, "data": {}}


def _pc_statuses():
    """All PC-side tool states in one request, cached briefly: the PC may be off."""
    if time.time() - _pc_status_cache["time"] < 10:
        return _pc_status_cache["data"]
    import pclink
    reply = pclink.PC.request("GET", "/api/tools")
    data = reply.get("data", {}).get("status", {}) if reply.get("online") and not reply.get("error") else {}
    offline = reply.get("error") or "PC not connected."
    result = {t: data.get(t) or _st("off", offline) for t, s in schema().items() if s["side"] == "pc"}
    _pc_status_cache.update(time=time.time(), data=result)
    return result


def all_status():
    has_root = root.available()
    pc = _pc_statuses()
    out = []
    for tool_id, tool in schema().items():
        st = pc[tool_id] if tool["side"] == "pc" else _safe_status(tool_id)
        out.append(dict(st, id=tool_id, title=tool["title"], icon=tool["icon"], side=tool["side"],
                        root=bool(tool.get("root")), available=has_root or not tool.get("root"),
                        actions=[a for a in tool["actions"] if not a.get("args")][:3]))
    return {"tools": out, "root": has_root}


# --------------------------------------------------------------------------------------
# PC-side tools: forwarded to the PC agent
# --------------------------------------------------------------------------------------
def _pc_tool(method, tool_id, payload=None):
    import pclink
    path = "/api/tool/" + tool_id
    reply = pclink.PC.request(method, path, payload)
    if not reply.get("online") or reply.get("error"):
        if method == "GET":
            return {"tool": spec(tool_id), "values": {}, "offline": True,
                    "status": _st("off", reply.get("error") or "PC not connected."),
                    "error": reply.get("error") or "PC not connected."}
        raise ActionError(reply.get("error") or "PC not connected.")
    return reply["data"]


# --------------------------------------------------------------------------------------
# Server status (Linux services)
# --------------------------------------------------------------------------------------
SERVICE_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,40}$")


def server_status():
    import linux
    info = {"root": root.available(), "installed": False, "running": False, "services": [], "disk": None, "uptime": None}
    info.update(linux.info())
    if not info["running"]:
        return info
    if not info["root"]:
        return _userland_status(info)
    wanted = [s for s in str(values("linux").get("services") or "").split() if SERVICE_RE.match(s)][:12]
    ok, out = linux.run_in_chroot(["sh", "-c", "for s in \"$@\"; do if rc-service \"$s\" status >/dev/null 2>&1; "
                                   "then echo \"$s up\"; else echo \"$s down\"; fi; done; df -k / | tail -1; cat /proc/uptime",
                                   "svc"] + wanted, 30)
    lines = out.splitlines() if ok else []
    for line in lines:
        parts = line.split()
        if len(parts) == 2 and parts[0] in wanted:
            info["services"].append({"name": parts[0], "up": parts[1] == "up"})
        elif len(parts) >= 6 and parts[-1] == "/":
            try:
                info["disk"] = {"total": int(parts[1]) * 1024, "used": int(parts[2]) * 1024}
            except ValueError:
                pass
        elif len(parts) == 2 and re.match(r"^\d+(\.\d+)?$", parts[0]):
            info["uptime"] = int(float(parts[0]))
    return info


def _userland_status(info):
    """Without root there is no init system: the one service is the SSH server the app runs."""
    import userland
    info["services"] = [{"name": "sshd", "up": True}]
    try:
        disk = os.statvfs(userland.base())
        info["disk"] = {"total": disk.f_blocks * disk.f_frsize, "used": (disk.f_blocks - disk.f_bfree) * disk.f_frsize}
    except OSError:
        pass
    return info


def service_action(name, op):
    import linux
    if not SERVICE_RE.match(str(name or "")) or op not in ("start", "stop", "restart"):
        raise ValidationError("unknown service or operation")
    if not root.available():
        if name != "sshd":
            raise ValidationError("Without root the only service is sshd.")
        if op in ("stop", "restart"):
            linux.stop()
        ok, text = (True, "sshd stopped.") if op == "stop" else linux.start()
        import hub
        hub.forget("server")
        return ok, text
    ok, out = linux.run_in_chroot(["rc-service", name, op], 60)
    notify.post("Server", f"{name}: {op} {'done' if ok else 'failed'}", "linux", "info" if ok else "error")
    import hub
    hub.forget("server")
    return ok, out.strip()[-300:] or (f"{name}: {op} done." if ok else f"{name}: {op} failed.")
