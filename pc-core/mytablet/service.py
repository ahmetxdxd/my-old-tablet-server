"""ONE background service: PC agent + adb forward keeper + Wi-Fi sync + battery guard.

Replaces tablet-daemon, the battery-guard daemon and the agent autostart. Installed as a systemd
user unit (Linux) or a per-user logon scheduled task (Windows).
"""

import os
import shlex
import shutil
import subprocess
import sys
import threading
import time

from . import compat
from . import adb as adb_mod
from . import agent, config, link, paths, wifi

UNIT_NAME = "my-tablet-server.service"
OLD_UNITS = ("tablet-server-sync.service", "tablet-pc-agent.service")
TASK_NAME = "MyTabletServer"
TICK_SECONDS = 5
GUARD_SECONDS = 120
MAX_CHARGE = 80
MIN_CHARGE = 45
FULL_CHARGE = 100


# --- battery guard (pure decision, unit tested) ----------------------------------------------------
def guard_decision(level, state):
    """'pause' at >= 80 %, 'resume' at <= 45 %, None in between (hysteresis keeps the last state)."""
    if level >= MAX_CHARGE and state != "paused":
        return "pause"
    if level <= MIN_CHARGE and state != "charging":
        return "resume"
    return None


def guard_state():
    return config.read_text("battery_guard.state", "unknown")


def guard_status_text(level=None):
    return f"Battery: {'%d%%' % level if level is not None else '?'}   Guard state: {guard_state()}   " \
           f"(keeps the battery between {MIN_CHARGE}% and {MAX_CHARGE}%; on: {config.service_settings()['battery_guard']})"


def apply_guard(lk, notify=None):
    """One guard pass for one tablet. Returns a short log line, or '' when nothing changed."""
    status = lk.status()
    level = (status.get("battery") or {}).get("percent")
    if level is None or not status.get("root"):
        return ""
    if level >= FULL_CHARGE and notify:
        notify("Tablet battery is at 100%. Prolonged full charge degrades the battery.")
    decision = guard_decision(level, guard_state())
    if not decision:
        return ""
    result = lk.action("charging", enable=(decision == "resume"))
    if not result.get("success"):
        return f"charging control failed: {result.get('message')}"
    config.write_private(config.path("battery_guard.state"), "paused" if decision == "pause" else "charging")
    return f"battery {level}%: charging {'paused' if decision == 'pause' else 'resumed'}"


# --- the loop ------------------------------------------------------------------------------------------
class Service:
    def __init__(self, adb=None, log=None, link_factory=None, network=None, notify=None):
        self.adb = adb or adb_mod.Adb()
        self.log = log or (lambda text: print(f"[service] {text}", flush=True))
        self.link_factory = link_factory or (lambda serial: link.usb_link(self.adb, serial, config.token()))
        self.network = network or wifi.current_network
        self.notify = notify
        self.last_ssid = None
        self.next_guard = {}

    def tick(self, now=None):
        now = now if now is not None else time.time()
        tablets = adb_mod.find_tablets(self.adb)
        if not tablets:
            self.last_ssid = None
            return
        settings = config.service_settings()
        network = self.network() if settings["wifi_sync"] else None
        changed = bool(network) and network.ssid != self.last_ssid
        for serial in tablets:
            try:
                lk = self.link_factory(serial)  # also (re)creates the adb forward
                if changed:
                    self.log(wifi.sync(lk, network))
                if settings["battery_guard"] and now >= self.next_guard.get(serial, 0):
                    self._guard(serial, lk, now)
            except (link.LinkError, adb_mod.AdbError) as exc:
                self.log(f"{serial}: {exc}")
        if changed:
            self.last_ssid = network.ssid

    def _guard(self, serial, lk, now):
        self.next_guard[serial] = now + GUARD_SECONDS
        line = apply_guard(lk, self.notify)
        if line:
            self.log(f"{serial}: {line}")

    def run_forever(self, stop=None):
        stop = stop or threading.Event()
        threading.Thread(target=self._serve_agent, daemon=True).start()
        while not stop.is_set():
            try:
                self.tick()
            except Exception as exc:  # the service must outlive any single failure
                self.log(f"error: {exc}")
            stop.wait(TICK_SECONDS)

    def _serve_agent(self):
        port = int(os.environ.get("PC_AGENT_PORT", agent.DEFAULT_PORT))
        try:
            agent.serve(os.environ.get("PC_AGENT_BIND", "0.0.0.0"), port)
        except OSError as exc:
            self.log(f"PC agent could not listen on port {port}: {exc}")


def desktop_notify(message):
    if shutil.which("notify-send"):
        subprocess.run(["notify-send", "-u", "critical", "Tablet battery warning", message], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, timeout=5)


def run():
    Service(notify=desktop_notify).run_forever()


# --- installing the service -----------------------------------------------------------------------------
def systemd_quote(arg):
    return '"' + arg.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'


def unit_text(python=None, launcher=None):
    python = python or sys.executable
    launcher = launcher or paths.LAUNCHER
    return "\n".join([
        "[Unit]", "Description=My Tablet Server (PC agent, adb forward, Wi-Fi sync, battery guard)",
        "After=network.target", "StartLimitIntervalSec=0", "",
        "[Service]", "Type=simple",
        f"ExecStart={systemd_quote(python)} {systemd_quote(launcher)} service run",
        "Restart=always", "RestartSec=30", "NoNewPrivileges=yes", "",
        "[Install]", "WantedBy=default.target", ""])


def unit_dir():
    return os.path.expanduser("~/.config/systemd/user")


def _systemctl(*args):
    done = subprocess.run(["systemctl", "--user", *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, **compat.TEXT,
                          stdin=subprocess.DEVNULL, timeout=30)
    return done.returncode == 0, (done.stdout + done.stderr).strip()


def have_systemd():
    if not shutil.which("systemctl"):
        return False
    try:
        return _systemctl("show-environment")[0]
    except (OSError, subprocess.TimeoutExpired):
        return False


def _schtasks(*args):
    done = subprocess.run(["schtasks", *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, **compat.TEXT,
                          stdin=subprocess.DEVNULL, timeout=30)
    return done.returncode == 0, (done.stdout + done.stderr).strip()


def _windows_command():
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    exe = pythonw if os.path.exists(pythonw) else sys.executable
    return f'"{exe}" "{paths.LAUNCHER}" service run'


def _migrate_old_units():
    for unit in OLD_UNITS:
        _systemctl("disable", "--now", unit)
        try:
            os.remove(os.path.join(unit_dir(), unit))
        except OSError:
            pass


def install():
    """Install and start the service. Returns a message."""
    config.token()  # create the pairing token on first use
    if os.name == "nt":
        ok, out = _schtasks("/Create", "/F", "/SC", "ONLOGON", "/TN", TASK_NAME, "/TR", _windows_command())
        if not ok:
            return f"Could not create the logon task ({out}). Start it by hand with: tablet service run"
        _schtasks("/Run", "/TN", TASK_NAME)
        return "Service installed as a logon task and started."
    if not have_systemd():
        spawn_detached()
        return "No systemd user session: started the service for this login only (re-run `tablet service install` after a reboot)."
    os.makedirs(unit_dir(), exist_ok=True)
    _migrate_old_units()
    with open(os.path.join(unit_dir(), UNIT_NAME), "w", encoding="utf-8") as handle:
        handle.write(unit_text())
    _systemctl("daemon-reload")
    ok, out = _systemctl("enable", "--now", UNIT_NAME)
    _systemctl("restart", UNIT_NAME)
    return "Service installed and running (systemd user unit)." if ok else f"Could not start the unit: {out}"


def uninstall():
    if os.name == "nt":
        _schtasks("/End", "/TN", TASK_NAME)
        _schtasks("/Delete", "/F", "/TN", TASK_NAME)
        return "Service removed."
    stop_detached()
    if shutil.which("systemctl"):
        for unit in (UNIT_NAME,) + OLD_UNITS:
            _systemctl("disable", "--now", unit)
            try:
                os.remove(os.path.join(unit_dir(), unit))
            except OSError:
                pass
        _systemctl("daemon-reload")
    return "Service removed."


def pidfile():
    return config.path("service.pid")


def spawn_detached():
    log = open(config.path("service.log"), "ab")
    kwargs = {"stdin": subprocess.DEVNULL, "stdout": log, "stderr": log}
    if os.name == "nt":
        kwargs["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen([sys.executable, paths.LAUNCHER, "service", "run"], **kwargs)
    config.write_private(pidfile(), str(proc.pid) + "\n")


def stop_detached():
    try:
        pid = int(config.read_text("service.pid"))
    except ValueError:
        return
    try:
        os.kill(pid, 15)
    except OSError:
        pass
    try:
        os.remove(pidfile())
    except OSError:
        pass


def agent_responding(port=agent.DEFAULT_PORT):
    try:
        lk = link.Link(f"http://127.0.0.1:{port}", "local", "PC agent", "")
        status, data = lk._send("GET", "/api/ping", b"", False, 2)
        return data if status == 200 else None
    except link.LinkError:
        return None


def status_text():
    ping = agent_responding(int(os.environ.get("PC_AGENT_PORT", agent.DEFAULT_PORT)))
    lines = ["PC agent: " + (f"running (id {ping.get('id')})" if ping else "not running  (start it: tablet service install)")]
    if os.name != "nt" and have_systemd() and os.path.exists(os.path.join(unit_dir(), UNIT_NAME)):
        lines.append("Service: " + _systemctl("is-enabled", UNIT_NAME)[1] + " / " + _systemctl("is-active", UNIT_NAME)[1])
    elif os.name == "nt":
        lines.append("Logon task: " + ("present" if _schtasks("/Query", "/TN", TASK_NAME)[0] else "not installed"))
    settings = config.service_settings()
    lines.append(f"Battery guard: {'on' if settings['battery_guard'] else 'off'}   Wi-Fi sync: {'on' if settings['wifi_sync'] else 'off'}")
    return "\n".join(lines)


def main_service(args):
    action = args[0] if args else "status"
    if action == "run":
        run()
    elif action == "install":
        print(install())
    elif action == "uninstall":
        print(uninstall())
    elif action == "status":
        print(status_text())
    elif action == "stop":
        stop_detached()
        if os.name == "nt":
            _schtasks("/End", "/TN", TASK_NAME)
        elif shutil.which("systemctl"):
            _systemctl("stop", UNIT_NAME)
        print("Service stopped.")
    elif action == "start":
        if os.name == "nt":
            _schtasks("/Run", "/TN", TASK_NAME)
        elif have_systemd() and os.path.exists(os.path.join(unit_dir(), UNIT_NAME)):
            _systemctl("start", UNIT_NAME)
        else:
            spawn_detached()
        print("Service started.")
    else:
        print("Usage: tablet service run | install | uninstall | start | stop | status", file=sys.stderr)
        return 2
    return 0


# --- `tablet pc-agent ...` and `tablet battery-guard ...` ---------------------------------------------------
def lan_address():
    from . import devices
    return devices.local_address()


def firewall_commands(port, ip):
    """-> ([argv], subnet): the rule that lets only the LAN reach the agent (ufw on Linux, netsh on Windows)."""
    subnet = (ip or "192.168.1.1").rsplit(".", 1)[0] + ".0/24"
    if os.name == "nt":
        return [["netsh", "advfirewall", "firewall", "add", "rule", "name=My Tablet Server PC agent", "dir=in",
                 "action=allow", "protocol=TCP", f"localport={port}", f"remoteip={subnet}"]], subnet
    return [["sudo", "ufw", "allow", "from", subnet, "to", "any", "port", str(port), "proto", "tcp",
             "comment", "My Tablet Server PC agent"]], subnet


def firewall_text(port, ip):
    commands, _subnet = firewall_commands(port, ip)
    return "\n".join(subprocess.list2cmdline(c) if os.name == "nt" else shlex.join(c) for c in commands)


def main_pc_agent(args, ask=input):
    action = args[0] if args else "status"
    port = int(os.environ.get("PC_AGENT_PORT", agent.DEFAULT_PORT))
    if action in ("start", "install-service"):
        print(install())
    elif action in ("stop", "uninstall-service"):
        print(uninstall() if action == "uninstall-service" else (stop_detached() or "PC agent stopped."))
        if action == "stop" and os.name != "nt" and shutil.which("systemctl"):
            _systemctl("stop", UNIT_NAME)
    elif action == "restart":
        print(install())
    elif action == "status":
        print(status_text())
        ip = lan_address()
        print(f"LAN address: http://{ip}:{port}" if ip else "LAN address: unknown")
        if config.agent_settings().get("allow_power"):
            print("Shutdown/reboot from the tablet is ENABLED.")
    elif action == "run":
        agent.serve(os.environ.get("PC_AGENT_BIND", "0.0.0.0"), port)
    elif action == "token":
        print(config.token())
    elif action == "rotate-token":
        config.rotate_token()
        print("New token created. Restart the service and re-pair the tablet: tablet service install && tablet panel pair")
    elif action == "allow-power" and len(args) > 1 and args[1] in ("on", "off"):
        config.set_agent_setting("allow_power", args[1] == "on")
        print("Shutdown/reboot from the tablet is now " + ("allowed." if args[1] == "on" else "disabled."))
    elif action == "firewall":
        return _firewall(port, ask)
    else:
        print("Usage: tablet pc-agent start|stop|restart|status|run|token|rotate-token|firewall|allow-power on|off", file=sys.stderr)
        return 2
    return 0


def _firewall(port, ask):
    ip = lan_address()
    if not ip:
        print("Could not determine the LAN address.", file=sys.stderr)
        return 1
    commands, subnet = firewall_commands(port, ip)
    if os.name != "nt" and not shutil.which("ufw"):
        print(f"No ufw found. If you use another firewall, allow tcp/{port} from {subnet}.")
        return 0
    print("Rule to add (allows only your LAN):\n  " + firewall_text(port, ip))
    if ask("Run it now? [y/N] ").strip().lower().startswith("y"):
        code = subprocess.call(commands[0])
        if code and os.name == "nt":
            print("Windows needs an administrator for this: open PowerShell as administrator and run the line above.")
        return code
    return 0


def main_battery_guard(args):
    action = args[0] if args else "check"
    if action == "daemon":
        run()
        return 0
    if action in ("on", "off"):
        config.set_service_setting("battery_guard", action == "on")
        print(f"Battery guard {action}. " + ("The PC service applies it: tablet service install" if action == "on" else ""))
        return 0
    lk = link.current()
    if action == "check":
        print(apply_guard(lk, desktop_notify) or "battery is in the healthy range, nothing to change.")
    status = lk.status()
    print(guard_status_text((status.get("battery") or {}).get("percent")) + ("" if status.get("root") else "   (no root: charging cannot be controlled)"))
    return 0
