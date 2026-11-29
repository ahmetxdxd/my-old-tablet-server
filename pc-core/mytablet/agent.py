"""
My Tablet Server - PC Agent

A tiny zero-dependency HTTP service that lets the Tablet Control Panel (running on the
tablet) read this PC's live status and trigger a short allow-list of actions.

Security:
  * Every /api/* call except /api/ping must carry an HMAC signature made with the pairing
    token (see panel_auth.py). The token itself never crosses the network.
  * Clients must come from a private / loopback / link-local address.
  * Repeated bad signatures lock a client address out for a minute.
  * Actions are an allow-list with validated arguments; nothing is passed through a shell.
  * Power actions (shutdown / reboot) are disabled unless "allow_power" is true in
    ~/.config/my-tablet-server/agent.json.
  * Ending processes needs "allow_kill"; shortcuts run only by id (pcshortcuts.py), never a
    command line sent by the tablet.
  * Pairing by code (POST /api/pair/claim) works only while `tablet pair` shows a code, which
    expires after a few minutes or a few wrong guesses (panel_auth.claim_*).
  * Webhooks (POST /hook/<id>/<secret>, rules.py) are not signed: the secret is in the address.
  * Runs inside `tablet service` (or `tablet pc-agent run`); metrics come from /proc on Linux and
    from ctypes on Windows (winsys.py).
"""

import ipaddress
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import compat
from . import config, panel_auth, pcmetrics

VERSION = 2
DEFAULT_PORT = 5056
MAX_BODY = 16 * 1024
IS_LINUX = sys.platform.startswith("linux")
IS_WINDOWS = os.name == "nt"
PAIR_FILE = "pair-code.json"
PAIR_MAX_FAILS = 5
PAIR_SECONDS = 300
TOOL_PATH_RE = re.compile(r"^/api/tool/([a-z0-9_]{1,32})$")
HOOK_PATH_RE = re.compile(r"^/hook/(h\d{1,6})/([A-Za-z0-9_-]{16,64})$")
STORE_FILE_RE = re.compile(r"^/api/store/file/((?:fdroid:)?[A-Za-z0-9_.-]{1,120})$")


def config_file():
    return config.path("agent.json")


# --------------------------------------------------------------------------------------
# Config / token (kept in config.py; thin names so the agent reads naturally)
# --------------------------------------------------------------------------------------
def load_token(create=True):
    return config.token(create)


def rotate_token():
    return config.rotate_token()


def load_config():
    return config.agent_settings()


# --------------------------------------------------------------------------------------
# Metrics (Linux, /proc and /sys only)
# --------------------------------------------------------------------------------------
def read_file(path, default=""):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read().strip()
    except OSError:
        return default


def run_quiet(argv, timeout=3):
    try:
        res = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **compat.TEXT,
                             timeout=timeout, stdin=subprocess.DEVNULL)
        return res.returncode, res.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return 127, ""


class Sampler(threading.Thread):
    """Background sampler: CPU %, network throughput and busiest processes."""

    def __init__(self):
        super().__init__(daemon=True)
        self.lock = threading.Lock()
        self.cpu = 0.0
        self.cpu_history = []
        self.net = {"rx": 0.0, "tx": 0.0}
        self.net_history = []
        self.top = []
        self.last_request = 0.0
        self._prev_cpu = None
        self._prev_net = None
        self._prev_proc = {}
        self._clk = os.sysconf("SC_CLK_TCK") if IS_LINUX else 100
        self._ncpu = os.cpu_count() or 1
        self._win_procs = None

    def touch(self):
        self.last_request = time.time()

    @staticmethod
    def _cpu_times():
        if IS_WINDOWS:
            from . import winsys
            return winsys.cpu_times()
        parts = read_file("/proc/stat").split("\n")[0].split()[1:]
        vals = [int(x) for x in parts]
        idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
        return sum(vals), idle

    @staticmethod
    def _net_bytes():
        if IS_WINDOWS:
            from . import winsys
            return winsys.net_bytes()
        rx = tx = 0
        for line in read_file("/proc/net/dev").split("\n")[2:]:
            if ":" not in line:
                continue
            name, data = line.split(":", 1)
            if name.strip() == "lo":
                continue
            cols = data.split()
            rx += int(cols[0])
            tx += int(cols[8])
        return rx, tx

    def _scan_processes(self, dt):
        if IS_WINDOWS:
            from . import winsys
            if self._win_procs is None:
                self._win_procs = winsys.ProcessSampler()
            return self._win_procs.sample(8)
        procs = {}
        top = []
        total_mem = int(re.search(r"MemTotal:\s+(\d+)", read_file("/proc/meminfo")).group(1)) or 1
        page = os.sysconf("SC_PAGE_SIZE")
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            raw = read_file(f"/proc/{pid}/stat")
            if not raw:
                continue
            try:
                name = raw[raw.index("(") + 1:raw.rindex(")")]
                fields = raw[raw.rindex(")") + 2:].split()
                ticks = int(fields[11]) + int(fields[12])
                rss = int(fields[21]) * page
            except (ValueError, IndexError):
                continue
            procs[pid] = ticks
            prev = self._prev_proc.get(pid)
            if prev is not None and dt > 0:
                pct = (ticks - prev) / self._clk / dt * 100.0 / self._ncpu  # share of total CPU
                top.append({"pid": int(pid), "name": name[:24], "cpu": round(pct, 1),
                            "mem": round(rss / 1024 / total_mem * 100, 1)})
        self._prev_proc = procs
        top.sort(key=lambda p: p["cpu"], reverse=True)
        return top[:8]

    def run(self):
        last = time.time()
        while True:
            time.sleep(2)
            now = time.time()
            dt = now - last
            last = now
            try:
                total, idle = self._cpu_times()
                if self._prev_cpu:
                    dtotal, didle = total - self._prev_cpu[0], idle - self._prev_cpu[1]
                    if dtotal > 0:
                        cpu = round(100.0 * (dtotal - didle) / dtotal, 1)
                        with self.lock:
                            self.cpu = cpu
                            self.cpu_history = (self.cpu_history + [cpu])[-60:]
                self._prev_cpu = (total, idle)

                rx, tx = self._net_bytes()
                if self._prev_net and dt > 0:
                    rate = {"rx": max(0.0, (rx - self._prev_net[0]) / dt), "tx": max(0.0, (tx - self._prev_net[1]) / dt)}
                    with self.lock:
                        self.net = rate
                        self.net_history = (self.net_history + [round(rate["rx"] + rate["tx"])])[-60:]
                self._prev_net = (rx, tx)

                # Process scanning is the expensive part: only while someone is watching.
                if now - self.last_request < 30 and load_config().get("share_processes", True) is not False:
                    top = self._scan_processes(dt)
                    with self.lock:
                        self.top = top
                else:
                    self._prev_proc = {}
                    with self.lock:
                        self.top = []
            except Exception as exc:  # never let the sampler die
                sys.stderr.write(f"[pc-agent] sampler error: {exc}\n")


SAMPLER = Sampler()


def meminfo():
    info = {}
    for line in read_file("/proc/meminfo").split("\n"):
        key, _, rest = line.partition(":")
        if rest:
            info[key] = int(rest.split()[0]) * 1024
    total = info.get("MemTotal", 0)
    avail = info.get("MemAvailable", info.get("MemFree", 0))
    swap_total = info.get("SwapTotal", 0)
    return {"total": total, "used": total - avail, "swap_total": swap_total,
            "swap_used": swap_total - info.get("SwapFree", 0)}


def temperatures():
    """Best-effort temperatures in degrees C from hwmon, CPU / GPU / NVMe first."""
    out = []
    base = "/sys/class/hwmon"
    try:
        entries = sorted(os.listdir(base))
    except OSError:
        return out
    priority = ("k10temp", "coretemp", "zenpower", "amdgpu", "nouveau", "nvidia", "nvme")
    for entry in entries:
        name = read_file(f"{base}/{entry}/name", entry)
        try:
            files = sorted(f for f in os.listdir(f"{base}/{entry}") if re.match(r"temp\d+_input$", f))
        except OSError:
            continue
        for fname in files[:1]:
            raw = read_file(f"{base}/{entry}/{fname}")
            label = read_file(f"{base}/{entry}/{fname.replace('_input', '_label')}", "")
            if raw.lstrip("-").isdigit():
                rank = next((i for i, p in enumerate(priority) if p in name), len(priority))
                out.append((rank, {"name": name, "label": label or name, "c": round(int(raw) / 1000, 1)}))
    out.sort(key=lambda item: item[0])
    return [item[1] for item in out[:6]]


def battery():
    base = "/sys/class/power_supply"
    try:
        for entry in sorted(os.listdir(base)):
            if read_file(f"{base}/{entry}/type") == "Battery":
                cap = read_file(f"{base}/{entry}/capacity")
                return {"percent": int(cap) if cap.isdigit() else None, "status": read_file(f"{base}/{entry}/status")}
    except OSError:
        pass
    return None


def disks():
    seen, out = set(), []
    good = {"ext4", "ext3", "btrfs", "xfs", "f2fs", "ntfs", "ntfs3", "fuseblk", "vfat", "exfat"}
    for line in read_file("/proc/mounts").split("\n"):
        parts = line.split()
        if len(parts) < 3 or parts[2] not in good or not parts[0].startswith("/dev/"):
            continue
        if parts[0] in seen or parts[1].startswith(("/boot", "/var/lib", "/snap")):
            continue
        seen.add(parts[0])
        try:
            usage = shutil.disk_usage(parts[1])
        except OSError:
            continue
        out.append({"mount": parts[1], "total": usage.total, "used": usage.used})
    return out[:4]


def default_iface():
    for line in read_file("/proc/net/route").split("\n")[1:]:
        cols = line.split()
        if len(cols) > 7 and cols[1] == "00000000":
            return cols[0]
    return None


def primary_mac():
    iface = default_iface()
    mac = read_file(f"/sys/class/net/{iface}/address") if iface else ""
    return mac if re.match(r"^[0-9a-f:]{17}$", mac) else None


def audio_state():
    """Master volume via PipeWire (wpctl) or PulseAudio (pactl)."""
    if shutil.which("wpctl"):
        rc, out = run_quiet(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"])
        m = re.search(r"([\d.]+)", out)
        if rc == 0 and m:
            return {"volume": round(float(m.group(1)) * 100), "muted": "[MUTED]" in out}
    if shutil.which("pactl"):
        rc, out = run_quiet(["pactl", "get-sink-volume", "@DEFAULT_SINK@"])
        m = re.search(r"(\d+)%", out)
        if rc == 0 and m:
            _, mute = run_quiet(["pactl", "get-sink-mute", "@DEFAULT_SINK@"])
            return {"volume": int(m.group(1)), "muted": "yes" in mute}
    return None


def media_state():
    if not shutil.which("playerctl"):
        return None
    rc, out = run_quiet(["playerctl", "metadata", "--format", "{{status}}\t{{artist}}\t{{title}}\t{{playerName}}"])
    if rc != 0 or not out:
        return None
    status, artist, title, player = (out.split("\t") + ["", "", "", ""])[:4]
    return {"status": status, "artist": artist[:80], "title": title[:100], "player": player}


def speakers_running():
    from . import speakers
    return speakers.is_running()


def host_processes_present(pattern):
    rc, _ = run_quiet(["pgrep", "-f", pattern])
    return rc == 0


def basic_status():
    """What other systems can report without /proc."""
    return {"hostname": socket.gethostname(), "os": platform.platform(), "kernel": platform.release(),
            "uptime": 0, "cpu": {"percent": 0, "cores": os.cpu_count() or 1, "history": [], "load": []},
            "memory": {"total": 0, "used": 0, "swap_total": 0, "swap_used": 0}, "temps": [], "battery": None,
            "disks": [], "net": {"rx": 0, "tx": 0, "history": []}, "top": [], "audio": None, "media": None,
            "services": {"stereo_speakers": False, "second_screen": False},
            "power_actions": bool(load_config().get("allow_power")), "time": time.time()}


def _sampled():
    SAMPLER.touch()
    with SAMPLER.lock:
        return (SAMPLER.cpu, list(SAMPLER.cpu_history), dict(SAMPLER.net), list(SAMPLER.net_history), list(SAMPLER.top))


def _windows_status():
    from . import winsys
    cpu, cpu_hist, net, net_hist, top = _sampled()
    return {
        "hostname": socket.gethostname(), "os": winsys.os_name(), "kernel": platform.release(), "uptime": winsys.uptime(),
        "cpu": {"percent": cpu, "cores": os.cpu_count() or 1, "history": cpu_hist, "load": []},
        "memory": winsys.memory(), "temps": [], "battery": winsys.battery(), "disks": winsys.disks(),
        "net": {"rx": round(net["rx"]), "tx": round(net["tx"]), "history": net_hist}, "top": top,
        "audio": None, "media": None,
        "services": {"stereo_speakers": speakers_running(), "second_screen": False},
        "power_actions": bool(load_config().get("allow_power")), "time": time.time(),
    }


def _linux_status():
    cpu, cpu_hist, net, net_hist, top = _sampled()
    load = read_file("/proc/loadavg").split()[:3]
    os_name = ""
    for line in read_file("/etc/os-release").split("\n"):
        if line.startswith("PRETTY_NAME="):
            os_name = line.split("=", 1)[1].strip('"')
    return {
        "hostname": socket.gethostname(),
        "os": os_name,
        "kernel": platform.release(),
        "uptime": int(float(read_file("/proc/uptime", "0").split()[0])),
        "cpu": {"percent": cpu, "cores": os.cpu_count() or 1, "history": cpu_hist,
                "load": [float(x) for x in load] if len(load) == 3 else []},
        "memory": meminfo(),
        "temps": temperatures(),
        "battery": battery(),
        "disks": disks(),
        "net": {"rx": round(net["rx"]), "tx": round(net["tx"]), "history": net_hist},
        "top": top,
        "audio": audio_state(),
        "media": media_state(),
        "services": {
            "stereo_speakers": speakers_running(),
            "second_screen": host_processes_present("krfb-virtualmonitor|x11vnc|wayvnc"),
        },
        "power_actions": bool(load_config().get("allow_power")),
        "time": time.time(),
    }


def collect_status():
    if IS_LINUX:
        status = _linux_status()
    elif IS_WINDOWS:
        status = _windows_status()
    else:
        return basic_status()
    cfg = load_config()
    status["gpu"] = pcmetrics.GPU.get()
    host = cfg.get("ping_host") or "1.1.1.1"
    status["ping"] = pcmetrics.PING.get(host) or {"host": host, "ms": None}
    status["processes"] = cfg.get("share_processes", True) is not False
    status["kill_allowed"] = bool(cfg.get("allow_kill"))
    if not status["processes"]:
        status["top"] = []
    if cfg.get("share_media", True) is False:
        status["media"] = None
    return status


# --------------------------------------------------------------------------------------
# Actions
# --------------------------------------------------------------------------------------
class ActionError(ValueError):
    pass


def run_action(argv, timeout=8):
    try:
        res = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **compat.TEXT,
                             timeout=timeout, stdin=subprocess.DEVNULL)
        return res.returncode == 0, res.stdout.strip()[-400:]
    except subprocess.TimeoutExpired:
        return True, "Started (still running)."
    except OSError as exc:
        return False, str(exc)


def need(tool):
    if not shutil.which(tool):
        raise ActionError(f"'{tool}' is not installed on the PC")


def clean_text(value, limit):
    text = re.sub(r"[\x00-\x1f\x7f]", " ", str(value or "")).strip()
    return text[:limit]


def act_volume_set(body):
    try:
        level = int(body.get("level"))
    except (TypeError, ValueError):
        raise ActionError("level must be an integer")
    level = max(0, min(100, level))
    if shutil.which("wpctl"):
        return run_action(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{level}%"])
    need("pactl")
    return run_action(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{level}%"])


def act_volume_step(delta):
    def go(_body):
        if shutil.which("wpctl"):
            return run_action(["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", f"{abs(delta)}%{'+' if delta > 0 else '-'}"])
        need("pactl")
        return run_action(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{delta:+d}%"])
    return go


def act_mute(_body):
    if shutil.which("wpctl"):
        return run_action(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"])
    need("pactl")
    return run_action(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "toggle"])


def player(command):
    def go(_body):
        need("playerctl")
        return run_action(["playerctl", command])
    return go


def act_lock(_body):
    # A systemd user service belongs to no login session, so the graphical one has to be named.
    rc, session = run_quiet(["loginctl", "show-user", str(os.getuid()), "-p", "Display", "--value"])
    if rc != 0 or not session:
        raise ActionError("no graphical login session found")
    return run_action(["loginctl", "lock-session", session])


def act_screen_off(_body):
    # DISPLAY is also set under Wayland (Xwayland), where xset succeeds without doing anything: try KDE first.
    if shutil.which("busctl"):
        ok, out = run_action(["busctl", "--user", "call", "org.kde.kglobalaccel", "/component/org_kde_powerdevil",
                              "org.kde.kglobalaccel.Component", "invokeShortcut", "s", "Turn Off Screen"])
        if ok:
            return ok, out
    if os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY") and shutil.which("xset"):
        return run_action(["xset", "dpms", "force", "off"])
    raise ActionError("no supported way to turn the screen off was found")


def act_notify(body):
    need("notify-send")
    title = clean_text(body.get("title") or "Tablet", 60)
    message = clean_text(body.get("message"), 200)
    if not message:
        raise ActionError("message is required")
    return run_action(["notify-send", "--app-name=My Tablet Server", "--", title, message])


def power(command):
    def go(_body):
        if not load_config().get("allow_power"):
            raise ActionError('power actions are disabled; run: tablet pc-agent allow-power on')
        return run_action(["systemctl", command])
    return go


def speakers_action(op):
    def go(_body):
        from . import speakers
        return speakers.agent_action(op)
    return go


def second_screen_stop(_body):
    from . import screen
    return screen.agent_stop()


def act_kill(body):
    if not load_config().get("allow_kill"):
        raise ActionError("ending processes is off; turn on 'Allow ending processes' in the PC app (PC agent tool)")
    try:
        pid = int(body.get("pid"))
    except (TypeError, ValueError):
        raise ActionError("pid must be a number")
    if pid <= 1 or pid == os.getpid():
        raise ActionError("that process cannot be ended")
    if IS_WINDOWS:
        from . import winsys
        return winsys.kill(pid)
    try:
        os.kill(pid, 15)
    except ProcessLookupError:
        return False, "That process has already ended."
    except PermissionError:
        return False, "That process belongs to another user; it cannot be ended from here."
    return True, "Asked the process to end."


def act_shortcut(body):
    from . import pcshortcuts
    shortcut_id = str(body.get("id") or "")
    if not pcshortcuts.ID_RE.match(shortcut_id):
        raise ActionError("unknown shortcut")
    return pcshortcuts.run(shortcut_id)


def windows_actions():
    """The same action names, done with Windows calls (winsys.py)."""
    from . import winsys

    def media(name):
        return lambda _b: winsys.media(name)

    def power_win(command):
        def go(_body):
            if not load_config().get("allow_power"):
                raise ActionError('power actions are disabled; run: tablet pc-agent allow-power on')
            return winsys.power(command)
        return go

    def volume_set(body):
        try:
            level = max(0, min(100, int(body.get("level"))))
        except (TypeError, ValueError):
            raise ActionError("level must be an integer")
        return winsys.volume_set(level)

    def notify(body):
        message = clean_text(body.get("message"), 200)
        if not message:
            raise ActionError("message is required")
        return winsys.notify(clean_text(body.get("title") or "Tablet", 60), message)

    table = {name: media(name) for name in winsys.VK}
    table.update({"volume_set": volume_set, "lock": lambda _b: winsys.lock(), "screen_off": lambda _b: winsys.screen_off(),
                  "suspend": lambda _b: winsys.suspend(), "notify": notify,
                  "poweroff": power_win("poweroff"), "reboot": power_win("reboot"),
                  "second_screen_stop": lambda _b: (False, "The second screen needs Linux with KDE on the PC.")})
    return table


_debloat_job = {"running": False}


def act_tablet_debloat(body):
    """The tablet (without root) asks the PC to freeze its apps over USB: adb may, the tablet's own apps may not.
    Runs in the background; the tablet gets a notification when it is done."""
    from . import adb as adb_mod, debloat, link
    op = body.get("op")
    if op not in ("apply", "restore", "speed"):
        raise ActionError("op must be apply, restore or speed")
    keep = [k for k in (body.get("keep") or []) if isinstance(k, str) and debloat.PACKAGE_RE.match(k)][:200]
    options = debloat.clean_options(body.get("options"))
    adb = adb_mod.Adb()
    try:
        serial = adb_mod.resolve_serial(adb, config.selected_device())
    except adb_mod.AdbError:
        serial = None
    if not serial:
        raise ActionError("Connect the tablet to this PC with a USB cable (USB debugging on), then try again.")
    if _debloat_job["running"]:
        raise ActionError("The PC is already working on it.")
    _debloat_job["running"] = True

    def work():
        try:
            if op == "restore":
                text, level = debloat.restore(adb, serial, say=lambda t: None), "info"
            elif op == "speed":
                text, level = debloat.speed(adb, serial, options), "info"
            else:
                text, level = debloat.apply(adb, serial, keep=keep, say=lambda t: None, options=options,
                                           home=body.get("home") is True), "info"
        except (RuntimeError, adb_mod.AdbError, OSError) as exc:
            text, level = str(exc), "error"
        finally:
            _debloat_job["running"] = False
        try:
            link.remote_action("panel_push", kind="notify", title="Speed & debloat", message=text, level=level)
        except Exception as exc:   # the result is in the agent log either way
            print(f"[pc-agent] debloat finished ({text}); could not tell the tablet: {exc}", flush=True)

    threading.Thread(target=work, daemon=True).start()
    return True, {"apply": "The PC is freezing the apps over USB; this takes a few minutes.",
                  "restore": "The PC is re-enabling the apps over USB.",
                  "speed": "The PC is applying the speed settings over USB."}[op]


ACTIONS = {
    "tablet_debloat": act_tablet_debloat,
    "media_play_pause": player("play-pause"),
    "media_next": player("next"),
    "media_previous": player("previous"),
    "media_stop": player("stop"),
    "volume_set": act_volume_set,
    "volume_up": act_volume_step(+5),
    "volume_down": act_volume_step(-5),
    "volume_mute": act_mute,
    "lock": act_lock,
    "screen_off": act_screen_off,
    "suspend": lambda b: run_action(["systemctl", "suspend"]),
    "notify": act_notify,
    "poweroff": power("poweroff"),
    "reboot": power("reboot"),
    "stereo_start": speakers_action("start"),
    "stereo_stop": speakers_action("stop"),
    "second_screen_stop": second_screen_stop,
    "kill": act_kill,
    "shortcut": act_shortcut,
}
if IS_WINDOWS:
    ACTIONS.update(windows_actions())


# --------------------------------------------------------------------------------------
# Pairing by code. `tablet pair` (or the PC app) writes the code to a private file the agent
# reads, so the two need not be the same process.
# --------------------------------------------------------------------------------------
_pair_fails = {"count": 0}


def start_pairing(seconds=PAIR_SECONDS):
    import secrets
    code = "%06d" % secrets.randbelow(1000000)
    config.save_json(PAIR_FILE, {"code": code, "expires": time.time() + seconds})
    _pair_fails["count"] = 0
    return code, seconds


def pairing_code():
    """The code being shown, or None."""
    data = config.load_json(PAIR_FILE, {})
    if not isinstance(data, dict) or not re.match(r"^\d{6}$", str(data.get("code", ""))):
        return None
    if time.time() > float(data.get("expires", 0)):
        stop_pairing()
        return None
    return data["code"]


def stop_pairing():
    try:
        os.remove(config.path(PAIR_FILE))
    except OSError:
        pass


def claim(data):
    """POST /api/pair/claim: returns (status, reply)."""
    code = pairing_code()
    if code is None:
        return 403, {"error": "No pairing code is shown on the PC. Run: tablet pair"}
    nonce, proof = str(data.get("nonce") or ""), data.get("proof")
    if not re.match(r"^[0-9a-f]{32}$", nonce):
        return 400, {"error": "bad request"}
    if not panel_auth.claim_check(code, nonce, proof):
        _pair_fails["count"] += 1
        if _pair_fails["count"] >= PAIR_MAX_FAILS:
            stop_pairing()
            return 403, {"error": "Too many wrong codes. Start pairing again on the PC."}
        return 403, {"error": "Wrong code."}
    reply = panel_auth.claim_seal(code, nonce, load_token())
    reply["hostname"] = socket.gethostname()      # the MAC address comes with the next /api/ping
    stop_pairing()
    return 200, reply


# --------------------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------------------
class RateLimiter:
    def __init__(self, limit=8, window=60):
        self.limit, self.window = limit, window
        self.fails = {}
        self.lock = threading.Lock()

    def blocked(self, ip):
        with self.lock:
            now = time.time()
            self.fails[ip] = [t for t in self.fails.get(ip, []) if now - t < self.window]
            return len(self.fails[ip]) >= self.limit

    def fail(self, ip):
        with self.lock:
            self.fails.setdefault(ip, []).append(time.time())


LIMITER = RateLimiter()
VERIFIER = None
TOKEN_FP = ""


ALLOWED_NETWORKS = [ipaddress.ip_network(n) for n in (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16",   # loopback, RFC 1918, link-local
    "::1/128", "fc00::/7", "fe80::/10",
)]


def client_allowed(ip):
    """Only LAN / loopback clients (explicit list: ipaddress.is_private also covers documentation ranges)."""
    try:
        addr = ipaddress.ip_address(ip.split("%")[0])
    except ValueError:
        return False
    if addr.version == 6 and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return any(addr in net for net in ALLOWED_NETWORKS if net.version == addr.version)


class Handler(BaseHTTPRequestHandler):
    server_version = "TabletPCAgent"
    sys_version = ""
    timeout = 15  # a silent client must not hold a thread forever

    def log_message(self, fmt, *args):
        sys.stderr.write("[pc-agent] %s %s\n" % (self.client_address[0], fmt % args))

    def reply(self, data, status=200):
        payload = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def authenticate(self, method, body):
        ip = self.client_address[0]
        if not client_allowed(ip):
            self.reply({"error": "forbidden"}, 403)
            return False
        if LIMITER.blocked(ip):
            self.reply({"error": "too many failed attempts"}, 429)
            return False
        ok, reason = VERIFIER.verify(method, self.path, body, self.headers)
        if not ok:
            if reason != "clock skew":
                LIMITER.fail(ip)
            self.reply({"error": "unauthorized", "reason": reason}, 401)
            return False
        return True

    def do_GET(self):
        if not client_allowed(self.client_address[0]):
            return self.reply({"error": "forbidden"}, 403)
        path = self.path.split("?", 1)[0]
        if path == "/api/ping":
            return self.reply({"app": "my-tablet-pc-agent", "version": VERSION, "hostname": socket.gethostname(),
                               "id": TOKEN_FP, "mac": primary_mac(), "time": time.time()})
        if path == "/api/store/search" or STORE_FILE_RE.match(path):
            if not self.authenticate("GET", b""):
                return
            return self.store_get(path)
        if path in ("/api/status", "/api/shortcuts", "/api/tools") or TOOL_PATH_RE.match(path):
            if not self.authenticate("GET", b""):
                return
            from . import pcshortcuts, pctools
            if path == "/api/status":
                return self.reply(collect_status())
            if path == "/api/shortcuts":
                return self.reply({"shortcuts": pcshortcuts.public_list()})
            if path == "/api/tools":
                return self.reply({"status": pctools.all_status()})
            try:
                return self.reply(pctools.describe(TOOL_PATH_RE.match(path).group(1)))
            except pctools.ToolError as exc:
                return self.reply({"error": str(exc)}, 404)
        self.reply({"error": "not found"}, 404)

    def store_get(self, path):
        """The tablet's store: search F-Droid, or fetch an app's APK (checked here, checked again there)."""
        from urllib.parse import parse_qs
        from . import fdroid, store
        query = {k: v[-1] for k, v in parse_qs(self.path.partition("?")[2]).items()}
        try:
            sdk = max(9, min(40, int(query.get("sdk", fdroid.DEFAULT_SDK))))
        except ValueError:
            sdk = fdroid.DEFAULT_SDK
        try:
            if path == "/api/store/search":
                return self.reply({"items": store.search(query.get("q", "")[:80], sdk)})
            item = store.find_any(STORE_FILE_RE.match(path).group(1), sdk)
            if item["kind"] != "apk":
                return self.reply({"error": "only apps are sent this way"}, 400)
            file_path = store.ensure_local_apk(item)
        except (store.StoreError, OSError) as exc:
            return self.reply({"error": str(exc)}, 404)
        self.send_response(200)
        self.send_header("Content-Type", "application/vnd.android.package-archive")
        self.send_header("Content-Length", str(os.path.getsize(file_path)))
        self.send_header("X-Sha256", item["files"][0].get("sha256", ""))
        self.end_headers()
        with open(file_path, "rb") as handle:
            shutil.copyfileobj(handle, self.wfile, 256 * 1024)

    def do_POST(self):
        if not client_allowed(self.client_address[0]):
            return self.reply({"error": "forbidden"}, 403)
        try:
            length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            length = 0
        if length > MAX_BODY:
            return self.reply({"error": "body too large"}, 413)
        body = self.rfile.read(length) if length > 0 else b""
        path = self.path.split("?", 1)[0]
        hook = HOOK_PATH_RE.match(path)
        tool = TOOL_PATH_RE.match(path)
        if path not in ("/api/action", "/api/pair/claim") and not hook and not tool:
            return self.reply({"error": "not found"}, 404)
        try:
            data = json.loads(body.decode() or "{}")
            if not isinstance(data, dict):
                raise ValueError
        except ValueError:
            return self.reply({"success": False, "message": "body must be a JSON object"}, 400)
        ip = self.client_address[0]
        if path == "/api/pair/claim" or hook:
            # unsigned: count every failure against the address
            if LIMITER.blocked(ip):
                return self.reply({"error": "too many failed attempts"}, 429)
            if hook:
                from . import rules
                status, reply = rules.run_hook(hook.group(1), hook.group(2), data)
            else:
                status, reply = claim(data)
            if status in (403, 404):
                LIMITER.fail(ip)
            return self.reply(reply, status)
        if not self.authenticate("POST", body):
            return
        if tool:
            return self.tool_post(tool.group(1), data)
        handler = ACTIONS.get(data.get("action"))
        if handler is None:
            return self.reply({"success": False, "message": "unknown action"}, 400)
        try:
            ok, output = handler(data)
        except ActionError as exc:
            return self.reply({"success": False, "message": str(exc)}, 400)
        self.reply({"success": ok, "message": output})

    def tool_post(self, tool_id, data):
        from . import pctools
        try:
            if "values" in data:
                return self.reply(pctools.set_values(tool_id, data["values"]))
            ok, message, extra = pctools.run_action(tool_id, str(data.get("action") or ""), data.get("args"))
        except pctools.ToolError as exc:
            return self.reply({"success": False, "message": str(exc)}, 400)
        self.reply({"success": ok, "message": message, "data": extra})


def make_server(bind="0.0.0.0", port=DEFAULT_PORT):
    """Prepare the verifier and return the (not yet serving) HTTP server."""
    global VERIFIER, TOKEN_FP
    token = load_token()
    VERIFIER = panel_auth.Verifier(token)
    TOKEN_FP = panel_auth.fingerprint(token)
    if (IS_LINUX or IS_WINDOWS) and not SAMPLER.is_alive():
        SAMPLER.start()
    start_rules()
    return ThreadingHTTPServer((bind, port), Handler)


def start_rules():
    from . import pctools, rules
    if pctools.ENGINE is None:
        pctools.ENGINE = rules.Engine(collect_status)
        pctools.ENGINE.start()


def serve(bind="0.0.0.0", port=DEFAULT_PORT):
    server = make_server(bind, port)
    print(f"[pc-agent] listening on {bind}:{port} (id {TOKEN_FP})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
