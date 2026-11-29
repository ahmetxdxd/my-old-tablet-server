"""The panel's data topics and its one live stream.

A widget declares the topics it needs (widgets.json `needs`). The panel asks for the topics of the page
on screen only, so an old tablet never samples what nobody looks at. Each topic has a loader and a
minimum age; results are cached and shared between every client.

  GET /api/data?topics=a,b      -> {"topics": {...}, "cursor": n, "events": [...]}   (polling fallback)
  GET /api/events?topics=a,b    -> text/event-stream                                 (EventSource)
"""

import json
import threading
import time

import notify

KEEPALIVE = 15
STREAM_TICK = 1.0
MAX_STREAM_SECONDS = 3600      # the page reconnects; keeps stuck threads from living forever

_cache = {}
_locks = {}
_guard = threading.Lock()


def _tablet():
    import status
    from features import modes
    data = status.tablet_status()
    data["mode"] = modes.current_mode()
    return data


def _state():
    import remote
    return remote.live_state()


def _pc():
    import pclink
    return pclink.PC.request("GET", "/api/status")


def _shortcuts():
    import pclink
    return pclink.PC.request("GET", "/api/shortcuts")


def _weather():
    import weather
    return weather.get_weather()


def _air():
    import weather
    return weather.get_air()


def _jarvis():
    import assistant
    return assistant.jarvis_state()


def _hermes():
    import hermes_tools
    return hermes_tools.overview()


def _mail():
    import hermes_tools
    return hermes_tools.MAIL.summary()


def _server():
    import tools
    return tools.server_status()


def _tools():
    import tools
    return tools.all_status()


def _alarms():
    import scheduler
    return scheduler.alarm_overview()


def _radio():
    import tools
    return tools.radio_stations()


def _store():
    import appstore
    return appstore.store_listing()


# name -> (loader, seconds a result stays fresh)
TOPICS = {
    "tablet": (_tablet, 5),
    "state": (_state, 4),
    "pc": (_pc, 2),
    "shortcuts": (_shortcuts, 30),
    "weather": (_weather, 60),
    "air": (_air, 600),
    "jarvis": (_jarvis, 2),
    "hermes": (_hermes, 15),
    "mail": (_mail, 20),
    "server": (_server, 15),
    "tools": (_tools, 10),
    "alarms": (_alarms, 20),
    "radio": (_radio, 60),
    "store": (_store, 5),
    "notify": (notify.items, 0),
    "values": (notify.values, 0),
}


def parse_topics(text):
    names = [t for t in (text or "").split(",") if t]
    return [t for t in dict.fromkeys(names) if t in TOPICS][:len(TOPICS)]


def get(topic, fresh=False):
    loader, max_age = TOPICS[topic]
    with _guard:
        lock = _locks.setdefault(topic, threading.Lock())
    with lock:   # one loader run per topic at a time; the others wait and share it
        cached = _cache.get(topic)
        if cached and not fresh and time.time() - cached[0] < max_age:
            return cached[1]
        try:
            data = loader()
        except Exception as exc:   # a broken source must not take the whole panel down
            data = {"error": f"{topic} is not available ({type(exc).__name__}: {str(exc)[:120]})"}
        _cache[topic] = (time.time(), data)
        return data


def forget(topic=None):
    if topic is None:
        _cache.clear()
    else:
        _cache.pop(topic, None)


def snapshot(topics, since=None):
    events = []
    cursor = notify.cursor()
    if since is not None:
        cursor, events = notify.events_since(since)
    return {"topics": {t: get(t) for t in topics}, "cursor": cursor,
            "events": [{"kind": k, "data": d} for k, d in events]}


def _frame(event, data):
    return ("event: %s\ndata: %s\n\n" % (event, json.dumps(data, separators=(",", ":")))).encode()


def stream(write, topics, since=None, clock=time.time):
    """Feeds one EventSource until the client goes away. `write` raises OSError when it has."""
    started = last_beat = clock()
    sent = {}
    due = {t: 0.0 for t in topics}
    cursor = notify.cursor() if since is None else since
    write(b"retry: 3000\n\n")
    while clock() - started < MAX_STREAM_SECONDS:
        now = clock()
        for topic in topics:
            if now < due[topic]:
                continue
            due[topic] = now + max(1, TOPICS[topic][1])
            payload = json.dumps(get(topic), sort_keys=True, separators=(",", ":"))
            if sent.get(topic) != payload:
                sent[topic] = payload
                write(("event: topic\ndata: {\"topic\":%s,\"data\":%s}\n\n" % (json.dumps(topic), payload)).encode())
                last_beat = now
        cursor, events = notify.events_since(cursor, wait=STREAM_TICK)
        for kind, data in events:
            write(_frame("panel", {"kind": kind, "data": data, "cursor": cursor}))
            last_beat = clock()
        if clock() - last_beat > KEEPALIVE:
            write(b": keep-alive\n\n")
            last_beat = clock()
