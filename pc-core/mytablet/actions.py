"""Validated tablet actions, shared by the CLI and the dashboard (the dashboard's allow-list).

Each entry validates its arguments and turns them into one remote action (Contract B).
Nothing here builds a shell string; every value is checked against a strict rule first.
"""

import ipaddress
import os
import re

from . import link

SCREENSAVERS = ("art", "aquarium", "fireplace", "matrix", "dvd")
RADIO_GENRES = ("lofi", "jazz", "classic", "chill", "rock", "stop")
MODES = ("linux", "android", "hybrid")
APPS = ("vlc", "browser", "anime", "terminal")
ANIME = ("app", "web", "play", "stop")
CCTV_OPS = ("start", "stop", "status", "list", "clean", "logs")
SCREENSAVER_OPTIONS = ("clock", "battery")
GAMES = ("2048", "blockinger", "frozenbubble", "luanti", "pixeldungeon", "solitaire")
POSITIONS = ("left", "right", "top", "bottom", "above", "below")
DEVICE_RE = re.compile(r"^(wifi:)?[A-Za-z0-9._:-]{1,64}$")
STORE_ID_RE = re.compile(r"^(fdroid:[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z0-9_]+)+|[a-z0-9][a-z0-9_-]{0,31})$")
MAX_TEXT = 300


class ValidationError(ValueError):
    pass


def v_choice(value, allowed, default=None, name="value"):
    value = default if value in (None, "") else value
    if value not in allowed:
        raise ValidationError(f"Invalid {name} {value!r}; allowed: {', '.join(allowed)}")
    return value


def v_int(value, low, high, name="value", default=None):
    if value in (None, "") and default is not None:
        return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValidationError(f"{name} must be an integer")
    if not low <= number <= high:
        raise ValidationError(f"{name} must be between {low} and {high}")
    return number


def v_text(value, name="text", required=True):
    text = re.sub(r"[\x00-\x1f\x7f]", " ", str(value or "")).strip()
    if required and not text:
        raise ValidationError(f"{name} is required")
    if len(text) > MAX_TEXT:
        raise ValidationError(f"{name} is too long")
    return text


def v_url_or_text(value, name="query"):
    return v_text(value, name)


def v_device(value):
    if value in (None, ""):
        return ""
    if not isinstance(value, str) or not DEVICE_RE.match(value):
        raise ValidationError("Invalid device id")
    return value


def v_ip(value):
    try:
        return str(ipaddress.ip_address(str(value).strip()))
    except ValueError:
        raise ValidationError("A valid IP address is required")


def v_store_item(value):
    if not isinstance(value, str) or not STORE_ID_RE.match(value):
        raise ValidationError("Invalid store item")
    return value


def v_remote_path(value):
    """A path on the tablet: absolute, no control characters, no '..'."""
    text = v_text(value, "path")
    if not text.startswith("/") or ".." in text.split("/"):
        raise ValidationError("path must be an absolute path on the tablet (e.g. /sdcard/Music/song.mp3)")
    return text


def v_local_file(value):
    text = v_text(value, "file")
    if not os.path.isfile(text):
        raise ValidationError(f"File not found on this PC: {text}")
    return text


# name -> (remote action, builder(body) -> kwargs). The keys are the allow-list for the tablet side.
TABLET_ACTIONS = {
    "screen_on": ("screen_on", lambda b: ({"level": v_int(b.get("level"), 0, 255, "level")} if b.get("level") not in (None, "") else {})),
    "screen_off": ("screen_off", lambda b: {}),
    "brightness": ("brightness", lambda b: {"level": v_int(b.get("level"), 0, 255, "level")}),
    "volume": ("volume", lambda b: {"level": v_int(b.get("level"), 0, 100, "level", default=80)}),
    "screensaver": ("screensaver", lambda b: {"kind": v_choice(b.get("kind"), SCREENSAVERS, "art", "screensaver")}),
    "screensaver_stop": ("screensaver_stop", lambda b: {}),
    "screensaver_option": ("screensaver_option", lambda b: {
        "name": v_choice(b.get("name"), SCREENSAVER_OPTIONS, name="option"),
        "value": v_choice(b.get("value"), ("on", "off"), name="value")}),
    "radio": ("radio", lambda b: _radio(b)),
    "alarm_play": ("alarm_play", lambda b: ({"name": v_text(b.get("name"), "name")} if b.get("name") else {})),
    "alarm_stop": ("alarm_stop", lambda b: {}),
    "alarm_list": ("alarm_list", lambda b: {}),
    "mode": ("mode", lambda b: {"mode": v_choice(b.get("mode"), MODES, name="mode")}),
    "app": ("app", lambda b: {"app": v_choice(b.get("app"), APPS, name="app")}),
    "open_panel": ("open_panel", lambda b: {}),
    "reboot": ("reboot", lambda b: {}),
    "debloat": ("debloat", lambda b: {}),
    "yt": ("yt", lambda b: {"query": v_url_or_text(b.get("query"), "song or URL")}),
    "yt_stop": ("yt_stop", lambda b: {}),
    "watch": ("watch", lambda b: {"query": v_url_or_text(b.get("query"), "video URL or search")}),
    "watch_stop": ("watch_stop", lambda b: {}),
    "play_sound": ("play_sound", lambda b: {"path": v_remote_path(b.get("path"))}),
    "sound_stop": ("sound_stop", lambda b: {}),
    "anime": ("anime", lambda b: _anime(b)),
    "cctv": ("cctv", lambda b: _cctv(b)),
    "status_text": ("status_text", lambda b: {}),
}


def _radio(body):
    if body.get("url"):
        url = v_text(body.get("url"), "url")
        if not re.match(r"^https?://", url):
            raise ValidationError("url must start with http:// or https://")
        return {"url": url}
    return {"genre": v_choice(body.get("genre"), RADIO_GENRES, "lofi", "genre")}


def _anime(body):
    kwargs = {"what": v_choice(body.get("what"), ANIME, "app", "anime command")}
    if body.get("arg"):
        kwargs["arg"] = v_text(body.get("arg"), "arg")
    return kwargs


def _cctv(body):
    kwargs = {"op": v_choice(body.get("op"), CCTV_OPS, name="cctv command")}
    if kwargs["op"] == "start":
        kwargs["max_gb"] = v_int(body.get("max_gb"), 1, 1000, "max_gb", default=5)
        kwargs["seg_min"] = v_int(body.get("seg_min"), 1, 240, "seg_min", default=10)
    return kwargs


def run_tablet_action(name, body, lk=None):
    """Validate and run one allow-listed tablet action. Returns {"success", "message", ...}."""
    if name not in TABLET_ACTIONS:
        raise ValidationError(f"Unknown action: {name}")
    remote_name, build = TABLET_ACTIONS[name]
    kwargs = build(body)
    return link.remote_action(remote_name, _link=lk, **kwargs)
