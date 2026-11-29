"""Things the tablet does on its own clock, PC or not: alarms, the battery guard, night schedules for
server mode and CCTV, and the radio sleep timer. One thread checks everything every few seconds.
"""

import datetime
import re
import threading
import time

import bridge
import notify
import root
from common import ActionError

TICK = 5
ALARM_LINE = re.compile(r"^\s*(?P<h>[01]?\d|2[0-3])[:.](?P<m>[0-5]\d)\s*(?P<days>[A-Za-z, ]*)$")
DAY_NAMES = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
DAY_SETS = {"": set(range(7)), "daily": set(range(7)), "everyday": set(range(7)), "weekdays": set(range(5)),
            "weekend": {5, 6}, "weekends": {5, 6}}
RING_MAX_SECONDS = 15 * 60

_state = {"ringing": None, "snoozed_until": None, "rung": set(), "sleep_at": None,
          "mode_applied": None, "cctv_applied": None, "guard": None}
_lock = threading.Lock()


def tool(name):
    import tools
    return tools.values(name)


# --------------------------------------------------------------------------------------
# Alarms
# --------------------------------------------------------------------------------------
def parse_alarms(text):
    """'07:30 weekdays' lines -> [{"time": "07:30", "days": [0..6], "label": text}]. Bad lines are skipped."""
    alarms = []
    for line in str(text or "").splitlines():
        found = ALARM_LINE.match(line)
        if not found:
            continue
        words = found["days"].lower().replace(" ", ",").strip(",")
        if words in DAY_SETS:
            days = DAY_SETS[words]
        else:
            days = {DAY_NAMES.index(d[:3]) for d in words.split(",") if d[:3] in DAY_NAMES}
            if not days:
                continue
        hhmm = "%02d:%02d" % (int(found["h"]), int(found["m"]))
        alarms.append({"time": hhmm, "days": sorted(days), "label": line.strip()})
    return alarms


def next_alarm(alarms, now=None):
    now = now or datetime.datetime.now()
    best = None
    for alarm in alarms:
        hour, minute = map(int, alarm["time"].split(":"))
        for offset in range(8):
            day = now + datetime.timedelta(days=offset)
            when = day.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if when > now and when.weekday() in alarm["days"]:
                if best is None or when < best[0]:
                    best = (when, alarm)
                break
    return best


def _set_volume(level):
    bridge.send("volume", str(int(level)))


def ring(reason="Alarm"):
    from features import audio
    cfg = tool("alarm")
    with _lock:
        _state["ringing"] = {"since": time.time(), "reason": reason}
        _state["snoozed_until"] = None
    target = int(cfg.get("volume") or 90)
    ramp = int(cfg.get("ramp") or 0)
    _set_volume(max(10, target // 4) if ramp else target)
    try:
        audio.alarm_play({"name": cfg.get("sound") or ""})
    except ActionError as exc:
        notify.post("Alarm sound missing", str(exc), "alarm", "warning")
        bridge.send("tone")
    if ramp:
        _set_volume(max(10, target // 4))   # alarm_play set its own level; start low again
    notify.signal("alarm", {"ringing": True, "reason": reason})
    notify.post(reason, time.strftime("%H:%M"), "alarm")


def stop_ringing():
    """Stop means stop: a pending snooze goes too (snooze() sets its own after this)."""
    from features import audio
    with _lock:
        was = _state["ringing"] is not None or _state["snoozed_until"] is not None
        _state["ringing"] = None
        _state["snoozed_until"] = None
    audio.alarm_stop({})
    notify.signal("alarm", {"ringing": False})
    return was


def snooze():
    minutes = int(tool("alarm").get("snooze") or 9)
    stop_ringing()
    with _lock:
        _state["snoozed_until"] = time.time() + minutes * 60
    return f"Snoozed for {minutes} minutes."


def _ramp_tick(now):
    ringing = _state["ringing"]
    if not ringing:
        return
    cfg = tool("alarm")
    elapsed = now - ringing["since"]
    if elapsed > RING_MAX_SECONDS:
        stop_ringing()
        return
    ramp = int(cfg.get("ramp") or 0)
    if ramp and elapsed <= ramp + TICK:
        target = int(cfg.get("volume") or 90)
        start = max(10, target // 4)
        _set_volume(start + (target - start) * min(1.0, elapsed / ramp))


def _alarm_tick(now_dt):
    alarms = parse_alarms(tool("alarm").get("alarms"))
    key_now = now_dt.strftime("%Y-%m-%d %H:%M")
    for alarm in alarms:
        if alarm["time"] == now_dt.strftime("%H:%M") and now_dt.weekday() in alarm["days"]:
            key = key_now + " " + alarm["label"]
            if key not in _state["rung"]:
                _state["rung"].add(key)
                ring("Alarm " + alarm["time"])
    _state["rung"] = {k for k in _state["rung"] if k.startswith(now_dt.strftime("%Y-%m-%d"))}
    snoozed = _state["snoozed_until"]
    if snoozed and time.time() >= snoozed:
        _state["snoozed_until"] = None
        ring("Snoozed alarm")


def alarm_overview():
    alarms = parse_alarms(tool("alarm").get("alarms"))
    upcoming = next_alarm(alarms)
    return {"alarms": alarms, "next": upcoming[0].strftime("%a %H:%M") if upcoming else None,
            "next_epoch": time.mktime(upcoming[0].timetuple()) if upcoming else None,
            "ringing": _state["ringing"] is not None, "snoozed_until": _state["snoozed_until"]}


# --------------------------------------------------------------------------------------
# Windows of time: "is it night now?"
# --------------------------------------------------------------------------------------
def inside(start, end, now_dt=None):
    now_dt = now_dt or datetime.datetime.now()
    try:
        s = datetime.time(*map(int, str(start).split(":")))
        e = datetime.time(*map(int, str(end).split(":")))
    except (TypeError, ValueError):
        return False
    t = now_dt.time()
    return s <= t < e if s <= e else (t >= s or t < e)


def _mode_tick(now_dt):
    cfg = tool("modes")
    if not cfg.get("schedule") or not root.available():
        return
    from features import modes
    want = "linux" if inside(cfg.get("from"), cfg.get("to"), now_dt) else "hybrid"
    if _state["mode_applied"] != want and modes.current_mode() != want:
        try:
            modes.set_mode({"mode": want})
            notify.post("Server mode", f"Switched to {want} on schedule.", "modes")
        except ActionError as exc:
            notify.post("Server mode", str(exc), "modes", "error")
    _state["mode_applied"] = want


def _cctv_tick(now_dt):
    cfg = tool("cctv")
    if not cfg.get("schedule"):
        _state["cctv_applied"] = None
        return
    from features import cctv
    want = "start" if inside(cfg.get("from"), cfg.get("to"), now_dt) else "stop"
    if _state["cctv_applied"] == want:
        return
    body = {"op": want}
    if want == "start":
        body.update(max_gb=int(cfg.get("max_gb") or 5), seg_min=int(cfg.get("seg_min") or 10))
    try:
        cctv.cctv(body)
    except ActionError as exc:
        notify.post("CCTV schedule", str(exc), "cctv", "error")
    _state["cctv_applied"] = want


def _battery_tick():
    cfg = tool("battery")
    if not cfg.get("enabled") or not root.available():
        _state["guard"] = None
        return
    import status
    percent, _status, _temp = status._battery()
    if percent is None:
        return
    from features import system
    low, high = int(cfg.get("low") or 45), int(cfg.get("high") or 80)
    want = "pause" if percent >= high else "charge" if percent <= low else _state["guard"]
    if want and want != _state["guard"]:
        try:
            system.charging({"enable": want == "charge"})
        except ActionError as exc:
            notify.post("Battery guard", str(exc), "battery", "error")
        _state["guard"] = want


def battery_guard_state():
    return _state["guard"]


# --------------------------------------------------------------------------------------
# Radio sleep timer
# --------------------------------------------------------------------------------------
def radio_started():
    minutes = int(tool("radio").get("sleep") or 0)
    _state["sleep_at"] = time.time() + minutes * 60 if minutes else None


def _sleep_tick():
    if _state["sleep_at"] and time.time() >= _state["sleep_at"]:
        _state["sleep_at"] = None
        bridge.send("stop-audio")
        notify.post("Radio", "Sleep timer: radio stopped.", "radio")


def sleep_timer():
    return _state["sleep_at"]


# --------------------------------------------------------------------------------------
def tick(now_dt=None, slow=True):
    """One pass. `slow` adds the jobs that only need a look every minute (they ask the app or su)."""
    now_dt = now_dt or datetime.datetime.now()
    steps = [lambda: _alarm_tick(now_dt), lambda: _ramp_tick(time.time()), _sleep_tick]
    if slow:
        steps += [lambda: _mode_tick(now_dt), lambda: _cctv_tick(now_dt), _battery_tick]
    for step in steps:
        try:
            step()
        except Exception as exc:   # one broken job must not stop the alarm clock
            print(f"[scheduler] {exc}", flush=True)


def loop(stop=None):
    count = 0
    while not (stop and stop.is_set()):
        tick(slow=count % 12 == 0)
        count += 1
        time.sleep(TICK)


def start():
    threading.Thread(target=loop, daemon=True, name="scheduler").start()

