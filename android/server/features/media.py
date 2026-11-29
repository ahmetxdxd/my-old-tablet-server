"""Video and YouTube: resolve a stream URL with yt-dlp, then hand it to the app's player."""

import importlib.util
import re
import sys

import bridge
import linux
import procs
import root
from common import ActionError, choice_arg, str_arg

RESOLVE_TIMEOUT = 90
YTDLP_TAG = "yt-dlp"
MISSING = "yt-dlp is not available. Install yt-dlp from the Store."
AUDIO_FORMAT = "ba/b"
VIDEO_FORMAT = "best[ext=mp4]/b/best"
URL_RE = re.compile(r"^https?://\S+$")
SEARCH_RE = re.compile(r"^ytsearch\d*:")
PACKAGE_RE = re.compile(r"^[A-Za-z][\w]*(\.[A-Za-z][\w]*)+$")
NO_ANIME = "Set an anime site or app first: Tools & settings > YouTube & anime."
VLC_PACKAGE = "org.videolan.vlc"
PLAYER_PACKAGES = (VLC_PACKAGE, "acr.browser.lightning")


def _target(query, allow_search_prefix=False):
    """A URL, or a one-result YouTube search. Never anything yt-dlp could mistake for an option."""
    if URL_RE.match(query):
        return query
    if allow_search_prefix and SEARCH_RE.match(query):
        return query
    return "ytsearch1:" + query.lstrip("-").strip()


def ytdlp_command():
    """How to run yt-dlp here: this Python if it can import it, else inside the Linux chroot."""
    if importlib.util.find_spec("yt_dlp"):
        return "local", [sys.executable, "-m", "yt_dlp"]
    if root.available() and linux.installed():
        return "chroot", ["yt-dlp"]
    return None, None


def _run_ytdlp(where, base, args):
    argv = base + args
    if where == "chroot":
        ok, out = root.chroot_run(["timeout", str(RESOLVE_TIMEOUT)] + argv, RESOLVE_TIMEOUT + 15)
        return out
    _code, out = procs.capture(argv, RESOLVE_TIMEOUT, YTDLP_TAG)
    return out


def resolve(target, fmt):
    """The direct stream URL for target, or raises ActionError."""
    where, base = ytdlp_command()
    if not where:
        raise ActionError(MISSING)
    common = ["-4", "--js-runtimes", "quickjs", "-g"]
    attempts = [["-f", fmt] if fmt else []]
    if fmt == VIDEO_FORMAT:
        attempts.append([])   # the old fallback: any format
    for extra in attempts:
        out = _run_ytdlp(where, base, common + extra + ["--", target])
        for line in out.splitlines():
            if URL_RE.match(line.strip()):
                return line.strip()
    raise ActionError("Stream resolution failed. Check the link and the network connection.")


def yt(body):
    query = str_arg(body, "query", 300)
    procs.stop(YTDLP_TAG)
    url = resolve(_target(query), AUDIO_FORMAT)
    ok, text = bridge.send("play-url", url)
    return ok, "Streaming audio to the tablet speakers." if ok else text


def yt_stop(_body):
    procs.stop(YTDLP_TAG)
    ok, text = bridge.send("stop-audio")
    return ok, "YouTube playback stopped." if ok else text


def _play_video(query):
    url = resolve(_target(query, allow_search_prefix=True), VIDEO_FORMAT)
    ok, text = bridge.send("video", url)
    return ok, "Now playing on the tablet screen." if ok else text


def watch(body):
    return _play_video(str_arg(body, "query", 300))


def _stop_video(kill=(VLC_PACKAGE,)):
    procs.stop(YTDLP_TAG)
    bridge.send("video", "stop")
    for package in kill:
        bridge.send("kill", package)


def watch_stop(_body):
    _stop_video()
    return True, "Playback stopped."


def _open_web(url):
    ok, text = bridge.send("open-url", url)
    return ok, "Opened in the browser." if ok else text


def _anime_setting(key, pattern):
    import tools        # tools imports the features
    value = str(tools.values("player").get(key) or "").strip()
    return value if pattern.match(value) else ""


def _anime_site():
    site = _anime_setting("anime_site", URL_RE)
    if not site:
        raise ActionError(NO_ANIME)
    return site


def open_anime():
    """The owner's anime app, else their anime site in the browser. Neither is set out of the box."""
    package = _anime_setting("anime_app", PACKAGE_RE)
    if package:
        ok, text = bridge.send("launch", package)
        if ok or not _anime_setting("anime_site", URL_RE):
            return ok, "Anime app opened." if ok else text
    return _open_web(_anime_site())


def anime(body):
    what = choice_arg(body, "what", {"app", "web", "play", "stop"})
    arg = str_arg(body, "arg", 500, required=False)
    if what == "app":
        return open_anime()
    if what == "web":
        if arg and not URL_RE.match(arg):
            raise ActionError("arg must be an http(s) address")
        return _open_web(arg or _anime_site())
    if what == "play":
        if not arg:
            raise ActionError("arg must be a video link or an anime name")
        return _play_video(arg)
    package = _anime_setting("anime_app", PACKAGE_RE)
    _stop_video(kill=((package,) if package else ()) + PLAYER_PACKAGES)
    return True, "All anime players stopped."
