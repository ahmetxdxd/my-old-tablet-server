"""The action table: every thing the tablet can be asked to do, by name.

The panel (loopback), the PC (signed remote API) and Jarvis all go through dispatch(), so there is
one allow-list, one set of argument checks and one place that refuses root-only work cleanly.
"""

import appstore
import linux
import pclink
import root
import weather
from common import ActionError, NeedsRoot, ValidationError, choice_arg, int_arg, str_arg
from features import audio, cctv, debloat, media, modes, screensaver, system

LINUX_OPS = {"install", "start", "stop", "status", "uninstall", "ssh_key", "harden"}
RUN_MAX_ARGS = 64
RUN_MAX_ARG_LENGTH = 4096
RUN_TIMEOUT_DEFAULT, RUN_TIMEOUT_MAX = 60, 600
SSH_KEY_MAX = 600


class Action:
    def __init__(self, func, needs_root=False):
        self.func = func
        self.needs_root = needs_root


def _linux(body):
    op = choice_arg(body, "op", LINUX_OPS)
    if op == "status":
        info = linux.info()
        text = ("installed" if info["installed"] else "not installed") + (", running" if info["running"] else "")
        return True, "Linux is " + text + ".", info
    if op == "install":
        key = str_arg(body, "key", SSH_KEY_MAX, required=False)
        zone = body["zone"] if system.ZONE_RE.match(str(body.get("zone") or "")) else _zone()
        if key:
            linux.valid_key(key)
        appstore.start_job("linux", lambda progress: linux.install(progress, key, zone))
        return True, "Installing Linux in the background (poll store_job)."
    if op == "uninstall":
        appstore.start_job("linux", linux.uninstall)
        return True, "Removing Linux in the background (poll store_job)."
    if op == "start":
        return linux.start()
    if op == "stop":
        return linux.stop()
    if op == "ssh_key":
        return linux.add_key_and_harden(str_arg(body, "key", SSH_KEY_MAX))
    return linux.harden()


def _zone():
    zone = weather.system_zone()
    return zone if system.ZONE_RE.match(zone) else "UTC"


def _run(body):
    argv = body.get("argv")
    if (not isinstance(argv, list) or not 0 < len(argv) <= RUN_MAX_ARGS
            or not all(isinstance(a, str) and 0 < len(a) <= RUN_MAX_ARG_LENGTH and "\0" not in a for a in argv)):
        raise ActionError(f"argv must be a list of 1 to {RUN_MAX_ARGS} non-empty strings")
    timeout = int_arg(body, "timeout", 1, RUN_TIMEOUT_MAX, RUN_TIMEOUT_DEFAULT)
    import tools
    allowed = str(tools.values("linux").get("allow") or "").split()
    if allowed and argv[0].rsplit("/", 1)[-1] not in allowed:
        raise ActionError(f"{argv[0]} is not on the Linux tool's allow-list ({', '.join(allowed)})")
    ok, out = linux.run_in_chroot(argv, timeout)
    return ok, out or ("Done." if ok else "Failed."), {"output": out}


def _store_list(_body):
    data = appstore.store_listing()
    return True, f"{len(data['items'])} items.", data


def _store_install(body):
    appstore.start_store_install(str_arg(body, "id", 40))
    return True, "Installing (poll store_job)."


def _store_job(_body):
    job = appstore.STORE_JOB.snapshot()
    return job["ok"] is not False, job["message"], job


def _pair(body):
    pclink.pair(body.get("pc_url"), body.get("token"))
    return True, "Paired."


# -- the panel layout and the tools (the PC editor and `tablet tool` use these) ---------------
def _layout_get(_body):
    import layout
    return True, "Layout.", {"layout": layout.load_saved(), "revision": layout.revision(),
                             "preview": layout.current().get("preview", False)}


def _layout_set(body):
    import layout
    saved = layout.save(body.get("layout"))
    return True, f"Saved {len(saved['pages'])} pages.", {"layout": saved}


def _layout_preview(body):
    import layout
    if body.get("stop"):
        return True, "Preview ended." if layout.end_preview() else "No preview was running."
    shown = layout.preview(body.get("layout"), int_arg(body, "seconds", 10, 1800, layout.PREVIEW_SECONDS))
    return True, "Previewing on the tablet.", {"layout": shown}


def _layout_template(body):
    import layout
    if body.get("reset"):
        return True, "Layout reset to the default pages.", {"layout": layout.reset()}
    saved = layout.apply_template(str_arg(body, "template", 32), body.get("page") or None, bool(body.get("replace")))
    return True, "Page added.", {"layout": saved}


def _tool_list(_body):
    import tools
    data = tools.all_status()
    return True, f"{len(data['tools'])} tools.", data


def _tool_get(body):
    import tools
    return True, "Tool.", tools.describe(str_arg(body, "tool", 32))


def _tool_set(body):
    import tools
    reply = tools.set_values(str_arg(body, "tool", 32), body.get("values"))
    return reply["success"], reply["message"], reply


def _tool_action(body):
    import tools
    return tools.run_action(str_arg(body, "tool", 32), str_arg(body, "op", 32), body.get("args"))


def _panel_push(body):
    import notify
    return notify.push(body)


ACTIONS = {
    # screen and sound
    "screen_off": Action(modes.screen_off),
    "screen_on": Action(modes.screen_on, needs_root=True),
    "brightness": Action(system.brightness),
    "volume": Action(audio.volume),
    "radio": Action(audio.radio),
    "play_sound": Action(audio.play_sound),
    "sound_stop": Action(audio.sound_stop),
    "alarm_play": Action(audio.alarm_play),
    "alarm_stop": Action(audio.alarm_stop),
    "alarm_list": Action(audio.alarm_list),
    "speakers": Action(system.speakers),
    # screensaver
    "screensaver": Action(screensaver.start),
    "screensaver_stop": Action(screensaver.stop),
    "screensaver_option": Action(screensaver.option),
    # video and web
    "yt": Action(media.yt),
    "yt_stop": Action(media.yt_stop),
    "watch": Action(media.watch),
    "watch_stop": Action(media.watch_stop),
    "anime": Action(media.anime),
    "cctv": Action(cctv.cctv),
    # apps and panel
    "app": Action(system.app),
    "open_panel": Action(system.open_panel),
    # modes and reports
    "mode": Action(modes.set_mode, needs_root=True),
    "status_text": Action(lambda body: modes.status_text()),
    "logs": Action(system.logs),
    # store and pairing
    "store_list": Action(_store_list),
    "store_install": Action(_store_install),
    "store_job": Action(_store_job),
    "pair": Action(_pair),
    # layout and tools
    "layout_get": Action(_layout_get),
    "layout_set": Action(_layout_set),
    "layout_preview": Action(_layout_preview),
    "layout_template": Action(_layout_template),
    "tool_list": Action(_tool_list),
    "tool_get": Action(_tool_get),
    "tool_set": Action(_tool_set),
    "tool_action": Action(_tool_action),
    "panel_push": Action(_panel_push),
    # root work
    "reboot": Action(system.reboot, needs_root=True),
    "debloat": Action(debloat.debloat),            # apply/restore/speed call root.require(); clean works without root
    "home_app": Action(debloat.home_app),
    "apps_list": Action(debloat.apps_list),
    "android_settings": Action(debloat.android_settings),
    "set_clock": Action(system.set_clock, needs_root=True),
    "charging": Action(system.charging, needs_root=True),
    "wifi_sync": Action(system.wifi_sync, needs_root=True),
    "adb_tcp": Action(system.adb_tcp, needs_root=True),
    "run": Action(_run),          # in the tablet's Linux: chroot with root, proot without
    "linux": Action(_linux),     # chroot with root, proot without: linux.py picks
}


def available_names():
    """What this tablet can do right now (root-only actions are left out on a stock tablet)."""
    has_root = root.available()
    return sorted(name for name, action in ACTIONS.items() if has_root or not action.needs_root or name == "linux")


def dispatch(body):
    """Runs one action. Returns (ok, message, data). Raises ActionError / ValidationError / NeedsRoot."""
    name = body.get("action")
    action = ACTIONS.get(name) if isinstance(name, str) else None
    if action is None:
        raise ValidationError("unknown action")
    if action.needs_root and not root.available():
        raise NeedsRoot()
    result = action.func(body)
    ok, message = result[0], result[1]
    return bool(ok), str(message), (result[2] if len(result) > 2 else None)
