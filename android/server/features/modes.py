"""Operation modes and the screen.

  linux    headless server: screen dark, Android apps and launcher stopped, Linux services on
  android  plain tablet: Linux services stopped, launcher in front
  hybrid   Android visible, heavy apps stopped, Linux services on

Only things this project started are stopped: named Android apps, the chroot's cron/tmux and the
Hermes gateway. Never the server itself, never "all python".
"""

import bridge
import config
import jarvis
import linux
import root
import status
from common import choice_arg, int_arg

MODES = {"linux", "android", "hybrid"}
LAUNCHER = "com.sec.android.app.launcher"
TERMINAL = "jackpal.androidterm"
SCREEN_BRIGHTNESS = 180
# Heavy apps that are stopped to free RAM
ANDROID_APPS = (
    "acr.browser.lightning", "free.rm.skytube.extra", "org.videolan.vlc", "com.android.chrome",
    "com.dropbox.android", "com.google.android.talk", "deezer.android.app", "com.sec.android.app.music",
    "com.google.android.apps.docs", "com.sec.android.app.samsungapps", "com.fingersoft.hillclimb",
    "com.mojang.minecraftpe", "com.rovio.angrybirdsgo", "com.kiloo.subwaysurf", "com.dotgears.flappybird",
    "com.rovio.angrybirds",
)
START_SERVICES = ("mkdir -p /var/run /var/empty /run; "
                  "pgrep -x sshd >/dev/null || /usr/sbin/sshd; "
                  "pgrep -x crond >/dev/null || { rm -f /var/run/crond.pid; /usr/sbin/crond; }")
STOP_SERVICES = "tmux kill-server; pkill -x crond; true"


def _force_stop(packages):
    """Root: `am force-stop`; the app's own killBackgroundProcesses is the weaker fallback."""
    if root.available():
        root.run("; ".join(f"am force-stop {pkg}" for pkg in packages), 60)
    else:
        for pkg in packages:
            bridge.send("kill", pkg)


def _drop_caches():
    root.run("sync; echo 3 > /proc/sys/vm/drop_caches", 20)


def freeze_android(include_launcher):
    _force_stop(((LAUNCHER,) if include_launcher else ()) + ANDROID_APPS)


def freeze_linux_services():
    if linux.installed():
        root.chroot_run(["sh", "-c", STOP_SERVICES], 30)
    _force_stop((TERMINAL,))
    jarvis.gateway_stop()


def start_linux_services():
    if linux.installed():
        root.chroot_run(["sh", "-c", START_SERVICES], 30)
    if jarvis.hermes_ready():
        jarvis.gateway_start()


def set_mode(body):
    mode = choice_arg(body, "mode", MODES)
    if mode == "linux":
        status.set_backlight(0)
        freeze_android(include_launcher=True)
        start_linux_services()
        summary = "Linux server mode: screen dark, Android apps stopped, Linux services running."
    elif mode == "android":
        freeze_linux_services()
        status.set_backlight(SCREEN_BRIGHTNESS)
        bridge.send("home")
        summary = "Android mode: Linux services stopped, launcher in front."
    else:
        freeze_android(include_launcher=False)
        status.set_backlight(SCREEN_BRIGHTNESS)
        bridge.send("home")
        start_linux_services()
        summary = "Hybrid mode: Android visible, Linux services running in the background."
    _drop_caches()
    config.update_config(mode=mode)
    return True, summary


def current_mode():
    return config.load_config().get("mode", "")


# -- screen ------------------------------------------------------------------------------
def screen_is_on():
    ok, out = root.run("dumpsys power", 15)
    return ("mScreenOn=true" in out or "state=ON" in out) if ok else True


def screen_off(_body):
    if root.available():
        if screen_is_on():
            ok, out = root.run("input keyevent 26", 10)     # the power key: the touch screen sleeps too
        else:
            ok, out = True, ""
        return ok, "Screen off. Wake it with the power button." if ok else out
    ok, text = bridge.send("screen-off")
    return ok, "Screen off." if ok else text


def screen_on(body):
    level = int_arg(body, "level", 1, 255, SCREEN_BRIGHTNESS)
    if not screen_is_on():
        root.run("input keyevent 26", 10)
    ok, out = status.set_backlight(level)
    bridge.send("panel")
    return ok, f"Screen on (brightness {level}/255)." if ok else out


def status_text():
    """The old `server-status` and `server-mode status` reports in one text."""
    data = status.tablet_status()
    gb = 1024 ** 3
    mem, disk, batt = data["memory"], data["disk"] or {}, data["battery"]
    info = linux.info()
    bright = data["brightness"]["value"]
    lines = [
        "MY TABLET SERVER",
        f"Device          : {data['model']}",
        f"Kernel          : {data['kernel']}",
        f"Uptime          : {data['uptime'] // 3600}h {data['uptime'] % 3600 // 60}m",
        f"Wi-Fi IP        : {data['ip'] or 'Disconnected'}",
        f"Battery         : {batt['percent'] if batt['percent'] is not None else '?'}% {batt['status']}".rstrip(),
        f"Battery temp    : {data['temp_c'] if data['temp_c'] is not None else '?'} C",
        f"CPU frequency   : {data['cpu_mhz'] or '?'} MHz",
        f"Display         : {'OFF' if bright == 0 else 'ON'} (brightness {bright if bright is not None else '?'}/{data['brightness']['max']})",
        f"Memory          : {mem['used'] / gb:.2f} / {mem['total'] / gb:.2f} GB used",
        f"Storage         : {disk.get('used', 0) / gb:.1f} / {disk.get('total', 0) / gb:.1f} GB used",
        f"Mode            : {current_mode() or 'not set'}",
        f"Root            : {'yes' if root.available() else 'no'}",
        f"Linux           : {'installed' if info['installed'] else 'not installed'}"
        + (", sshd running" if info["ssh"] else ""),
    ]
    return True, "\n".join(lines), {"mode": current_mode()}
