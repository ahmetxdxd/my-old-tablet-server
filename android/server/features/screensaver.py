"""Video screensavers, played by the Android app (ScreensaverActivity)."""

import os
import re

import bridge
import root
import status
from common import ActionError, choice_arg, read_file, str_arg

CATALOG_DIR = "/sdcard/Screensavers"
KIND_FILES = {"art": "aero_art.mp4", "aquarium": "aquarium.mp4", "fireplace": "fireplace.mp4",
              "matrix": "matrix.mp4", "dvd": "dvd.mp4"}
# Names the old `screensaver` command also understood
ALIASES = {"aero": "art", "aqua": "aquarium", "fire": "fireplace", "hacker": "matrix", "bouncing-dvd": "dvd", "dvd-logo": "dvd"}
OPTIONS = {"clock", "battery", "date"}
SWITCH_WORDS = {"on": "on", "true": "on", "1": "on", "off": "off", "false": "off", "0": "off"}
START_BRIGHTNESS = 180
VIDEO_EXTENSIONS = (".mp4",)


def kind_names():
    return sorted(KIND_FILES)


def _video_path(body):
    if body.get("path"):
        path = str_arg(body, "path", 1000)
        if not os.path.isabs(path) or not path.lower().endswith(VIDEO_EXTENSIONS):
            raise ActionError("path must be the absolute path of an .mp4 file")
        return path
    kind = body.get("kind")
    kind = ALIASES.get(kind, kind)
    return os.path.join(CATALOG_DIR, KIND_FILES[choice_arg({"kind": kind}, "kind", set(KIND_FILES))])


def _light_the_screen():
    """The old script switched the backlight on first; only root can touch it."""
    if root.available():
        value = status.backlight_paths()[0]
        current = read_file(value, "0") if value else "0"
        if current in ("0", ""):
            status.set_backlight(START_BRIGHTNESS)


def start(body):
    path = _video_path(body)
    if not os.path.isfile(path):
        raise ActionError(f"File not found: {path}. Put the screensaver video there first.")
    _light_the_screen()
    ok, text = bridge.send("screensaver", path)
    return ok, f"Screensaver started: {os.path.basename(path)[:-4]}." if ok else text


def stop(_body):
    ok, text = bridge.send("screensaver", "stop")
    return ok, "Screensaver stopped." if ok else text


def option(body):
    name = choice_arg(body, "name", OPTIONS)
    word = SWITCH_WORDS.get(str(body.get("value")).lower())
    if word is None:
        raise ActionError("value must be on or off")
    ok, text = bridge.send("screensaver-opt", f"{name} {word}")
    return ok, f"Screensaver {name}: {word}." if ok else text


STATE_RE = re.compile(r"^on (?P<path>.+?) clock=(?P<clock>[01]) battery=(?P<battery>[01]) date=(?P<date>[01])$")


def state():
    """{"on": bool, "path": str, "clock": bool, "battery": bool, "date": bool} from the app.

    The app answers `off` or `on <path> clock=1 battery=1 date=1`; the path may contain spaces.
    """
    ok, text = bridge.send("screensaver-state")
    found = STATE_RE.match(text.strip()) if ok else None
    if not found:
        return {"on": ok and text.strip().startswith("on"), "path": "", "clock": None, "battery": None, "date": None}
    return {"on": True, "path": found["path"], "clock": found["clock"] == "1", "battery": found["battery"] == "1",
            "date": found["date"] == "1"}
