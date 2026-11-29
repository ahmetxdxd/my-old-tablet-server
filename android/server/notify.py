"""Notifications, pushed values and panel commands (show a page): the event side of the panel.

Anything may post here: the PC (rules and webhooks, through the signed remote API), Hermes, the alarm
scheduler and the server itself. The panel receives each event through the live stream (hub.py).
"""

import re
import threading
import time

from common import ValidationError

KEEP = 50
MAX_VALUES = 64
KEY_RE = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")
LEVELS = ("info", "success", "warning", "error")

_lock = threading.Lock()
_items = []
_values = {}
_events = []          # (seq, kind, data): what the stream still has to deliver
_seq = {"n": 0}
_cond = threading.Condition(_lock)


def _clip(value, limit):
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", str(value or ""))[:limit]


def _emit(kind, data):
    """Caller holds the lock."""
    _seq["n"] += 1
    _events.append((_seq["n"], kind, data))
    del _events[:-200]
    _cond.notify_all()


def post(title, message="", source="tablet", level="info"):
    item = {"id": _seq["n"] + 1, "time": time.time(), "title": _clip(title, 80) or "Notification",
            "message": _clip(message, 400), "source": _clip(source, 20), "level": level if level in LEVELS else "info"}
    with _lock:
        _items.insert(0, item)
        del _items[KEEP:]
        _emit("notify", item)
    return item


def items():
    with _lock:
        return list(_items)


def clear():
    with _lock:
        _items[:] = []
        _emit("notify_clear", {})


def set_value(key, value, label=None):
    if not isinstance(key, str) or not KEY_RE.match(key):
        raise ValidationError("value names are 1-40 letters, digits, dots, dashes or underscores")
    entry = {"value": _clip(value, 120), "time": time.time()}
    if label:
        entry["label"] = _clip(label, 40)
    with _lock:
        if key not in _values and len(_values) >= MAX_VALUES:
            oldest = min(_values, key=lambda k: _values[k]["time"])
            _values.pop(oldest)
        _values[key] = entry
        _emit("value", {"key": key, "entry": entry})
    return entry


def values():
    with _lock:
        return dict(_values)


def show_page(page, seconds=0):
    with _lock:
        _emit("show_page", {"page": _clip(page, 40), "seconds": max(0, min(3600, int(seconds or 0)))})


def signal(kind, data=None):
    """Any other panel event (layout changed, alarm ringing...)."""
    with _lock:
        _emit(kind, data or {})


def cursor():
    with _lock:
        return _seq["n"]


def events_since(seq, wait=0.0):
    """Events newer than `seq`, waiting up to `wait` seconds for one. Returns (new_seq, [(kind, data)])."""
    with _cond:
        if wait and not any(s > seq for s, _k, _d in _events):
            _cond.wait(wait)
        fresh = [(s, k, d) for s, k, d in _events if s > seq]
        # A cursor from before a restart is larger than ours: start again from now
        new_seq = fresh[-1][0] if fresh else min(seq, _seq["n"])
        return new_seq, [(k, d) for _s, k, d in fresh]


def push(body):
    """The `panel_push` remote action: one place for the PC's rules and webhooks."""
    kind = body.get("kind")
    if kind == "notify":
        item = post(body.get("title"), body.get("message"), body.get("source") or "pc", body.get("level") or "info")
        return True, "Notification shown.", item
    if kind == "value":
        entry = set_value(body.get("key"), body.get("value"), body.get("label"))
        return True, "Value updated.", entry
    if kind == "show_page":
        show_page(body.get("page"), body.get("seconds"))
        return True, "Page shown."
    if kind == "clear":
        clear()
        return True, "Notifications cleared."
    raise ValidationError("kind must be notify, value, show_page or clear")
