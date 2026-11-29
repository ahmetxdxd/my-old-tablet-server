"""Audio: internet radio, sound files and the alarm. All playback is the Android app's (bridge)."""

import os
import re

import bridge
import config
from common import ActionError, int_arg, str_arg

RADIO_PRESETS = {
    "lofi": ("https://stream.zeno.fm/f3wvbbqmdg8uv", "Lofi Hip Hop Radio"),
    "jazz": ("http://stream.srg-ssr.ch/m/rjs/mp3_128", "Radio Swiss Jazz"),
    "classic": ("http://stream.srg-ssr.ch/m/rsc_de/mp3_128", "Radio Swiss Classic"),
    "chill": ("https://stream.zeno.fm/0r0xa792kwzuv", "Chillout Lounge Radio"),
    "rock": ("http://stream.rockantenne.de/rockantenne/stream/mp3", "Rock Antenne"),
}
RADIO_STOP = ("stop", "off")
URL_RE = re.compile(r"^https?://[^\s\"'<>`\\]{3,500}$")
SYSTEM_ALARM_DIR = "/system/media/audio/alarms"
ALARM_VOLUME = 90
ALARM_NAME_RE = re.compile(r"^[\w][\w .()+-]{0,99}$")
FILE_ROOTS = ("/sdcard/", "/storage/", "/system/media/", "/mnt/sdcard/")
AUDIO_EXTENSIONS = (".mp3", ".ogg", ".wav", ".m4a", ".aac", ".flac", ".opus", ".3gp", ".amr", ".mid")


def custom_alarm_dir():
    return os.environ.get("TABLET_ALARM_DIR") or os.path.join(config.DROP_DIR, "alarms")


def valid_url(text):
    return bool(URL_RE.match(text or ""))


def stop_audio():
    ok, text = bridge.send("stop-audio")
    return ok, "Playback stopped." if ok else text


def radio(body):
    station = str_arg(body, "genre", 500, required=False) or str_arg(body, "url", 500, required=False)
    if not station:
        raise ActionError("genre or url is required")
    if station in RADIO_STOP:
        return stop_audio()
    if station in RADIO_PRESETS:
        url, name = RADIO_PRESETS[station]
    elif valid_url(station):
        url, name = station, f"Custom Stream ({station})"
    else:
        raise ActionError("genre must be one of: %s, stop, or an http(s) stream URL" % ", ".join(sorted(RADIO_PRESETS)))
    ok, text = bridge.send("play-url", url)
    return ok, f"Tuning in to {name}." if ok else text


def _inside_allowed_roots(path):
    real = os.path.realpath(path)
    return any(real.startswith(root) for root in FILE_ROOTS) or real.startswith(os.path.realpath(custom_alarm_dir()) + os.sep)


def play_sound(body):
    target = str_arg(body, "path", 1000)
    if valid_url(target):
        ok, text = bridge.send("play-url", target)
        return ok, "Playing." if ok else text
    if not os.path.isabs(target) or not target.lower().endswith(AUDIO_EXTENSIONS):
        raise ActionError("path must be an absolute path to an audio file, or an http(s) URL")
    if not _inside_allowed_roots(target):
        raise ActionError("that folder is not allowed; use shared storage (/sdcard)")
    if not os.path.isfile(target):
        raise ActionError(f"File not found: {target}")
    ok, text = bridge.send("play-url", os.path.realpath(target))
    return ok, f"Playing {os.path.basename(target)}." if ok else text


def sound_stop(_body):
    return stop_audio()


def _list_dir(folder):
    try:
        return sorted(n for n in os.listdir(folder) if os.path.isfile(os.path.join(folder, n)))
    except OSError:
        return []


def alarm_list(_body):
    data = {"custom": _list_dir(custom_alarm_dir()), "system": _list_dir(SYSTEM_ALARM_DIR)}
    lines = ["System alarms: " + (", ".join(data["system"]) or "none")]
    if data["custom"]:
        lines.append(f"Custom alarms ({custom_alarm_dir()}): " + ", ".join(data["custom"]))
    return True, "\n".join(lines), data


def find_alarm(name=None):
    """Same lookup order as always: a file by name in the custom folder, then the system folder,
    then the first system .ogg. None means: use the built-in chime."""
    if name:
        if not ALARM_NAME_RE.match(name):
            raise ActionError("that is not a valid alarm name")
        for folder in (custom_alarm_dir(), SYSTEM_ALARM_DIR):
            candidate = os.path.join(folder, name)
            if os.path.isfile(candidate):
                return candidate
    oggs = [n for n in _list_dir(SYSTEM_ALARM_DIR) if n.endswith(".ogg")]
    return os.path.join(SYSTEM_ALARM_DIR, oggs[0]) if oggs else None


def alarm_play(body):
    name = str_arg(body, "name", 100, required=False)
    if name == "play":
        name = ""
    path = find_alarm(name or None)
    bridge.send("volume", str(ALARM_VOLUME))
    if path:
        ok, text = bridge.send("play-url", path)
        return ok, f"Playing alarm: {os.path.basename(path)}." if ok else text
    ok, text = bridge.send("tone")
    return ok, "Playing the wake-up chime." if ok else text


def alarm_stop(_body):
    ok, text = bridge.send("stop-audio")
    return ok, "Alarm stopped." if ok else text


def volume(body):
    ok, text = bridge.send("volume", str(int_arg(body, "level", 0, 100)))
    return ok, text or "Volume set."
