"""PC audio to tablet speakers.

Direct mode (default): capture the default sink's monitor (`parec`, else `pw-record`) and stream raw
PCM s16le 44.1 kHz stereo to port 4711 of every tablet. USB: through an adb forward. Wi-Fi: remote
action `speakers open` returns a one-time key, sent as `KEY <key>\\n` before the audio. The socket
pumping is plain Python (no socat) and reconnects on failure. With several tablets each one gets
the stream and a channel choice (left / right / both) made by remixing the PCM before sending.

Snapcast mode (`--snapcast`) is kept for people who want it: snapserver on this PC, snapclient on
the tablet's chroot piping into the same port 4711.
"""

import collections
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from array import array

from . import compat
from . import adb as adb_mod
from . import config, devices, link, paths

PCM_PORT = 4711
FRAME_BYTES = 4                      # s16le stereo
CHUNK_BYTES = 4096                   # about 23 ms
QUEUE_CHUNKS = 8                     # drop the oldest audio instead of letting latency grow
SAMPLE_RATE = 44100
CHANNELS = ("left", "right", "both")
RECONNECT_DELAY = 0.5
DEFAULT_VOLUME = 80
SNAP_PORT = 1704
SNAPCAST_APP = "de.badaix.snapcast"
SNAPCLIENT_SHELL = ("pkill -f snapclient; nohup sh -c 'snapclient --player file:filename=stdout tcp://%s:1704 "
                    "2>/dev/null | nc 127.0.0.1 4711 >/dev/null 2>&1' >/dev/null 2>&1 &")


class SpeakerError(Exception):
    pass


# --- pure audio / protocol pieces (unit tested) -------------------------------------------------------
def remix(chunk, channel):
    """Copy of an s16le stereo chunk with both output channels taken from `channel`."""
    if channel == "both":
        return chunk
    if channel not in ("left", "right"):
        raise ValueError(f"unknown channel: {channel}")
    whole = len(chunk) - len(chunk) % FRAME_BYTES
    samples = array("h")
    samples.frombytes(chunk[:whole])
    if sys.byteorder == "big":
        samples.byteswap()
    if channel == "left":
        samples[1::2] = samples[0::2]
    else:
        samples[0::2] = samples[1::2]
    if sys.byteorder == "big":
        samples.byteswap()
    return samples.tobytes()


def assign_channels(names, overrides=None):
    """One tablet plays both channels; with several, the first is left and every other one is right."""
    overrides = overrides or {}
    channels = {}
    for index, name in enumerate(names):
        default = "both" if len(names) == 1 else ("left" if index == 0 else "right")
        channels[name] = overrides.get(name, default)
        if channels[name] not in CHANNELS:
            raise SpeakerError(f"Channel for {name} must be left, right or both.")
    return channels


def handshake(key):
    if not re.match(r"^[A-Za-z0-9_-]{4,128}$", key or ""):
        raise SpeakerError("The tablet returned an unusable speaker key.")
    return f"KEY {key}\n".encode()


def extract_key(result):
    data = result.get("data") or {}
    if isinstance(data, dict) and data.get("key"):
        return str(data["key"])
    words = (result.get("message") or "").split()
    return words[-1] if words else ""


def capture_command():
    if shutil.which("parec"):
        return ["parec", "-d", "@DEFAULT_SINK@.monitor", f"--rate={SAMPLE_RATE}", "--channels=2", "--format=s16le",
                "--latency-msec=15", "--process-time-msec=15"]
    if shutil.which("pw-record"):
        return ["pw-record", "--rate", str(SAMPLE_RATE), "--channels", "2", "--format", "s16", "--raw",
                "-P", "{ stream.capture.sink=true }", "-"]
    raise SpeakerError("Streaming PC audio needs `parec` (PulseAudio / pipewire-pulse) or `pw-record` (PipeWire). "
                       "Install pulseaudio-utils or pipewire-bin. This feature is Linux only.")


# --- one tablet's sender ---------------------------------------------------------------------------------
class Sink(threading.Thread):
    """Owns one tablet connection: remixes, queues (bounded) and reconnects forever."""

    def __init__(self, name, channel, connect, log=print):
        super().__init__(daemon=True)
        self.name_, self.channel, self.connect_fn, self.log = name, channel, connect, log
        self.queue = collections.deque(maxlen=QUEUE_CHUNKS)
        self.wake = threading.Event()
        self.stop_flag = threading.Event()
        self.connected = False
        self.last_error = None

    def push(self, chunk):
        self.queue.append(remix(chunk, self.channel))
        self.wake.set()

    def stop(self):
        self.stop_flag.set()
        self.wake.set()

    def run(self):
        sock = None
        while not self.stop_flag.is_set():
            if sock is None:
                sock = self._connect()
                if sock is None:
                    self.stop_flag.wait(RECONNECT_DELAY)
                    continue
            if not self.queue:
                self.wake.wait(0.2)
                self.wake.clear()
                continue
            try:
                sock.sendall(self.queue.popleft())
            except (OSError, IndexError):
                self._drop(sock)
                sock = None
        if sock:
            self._drop(sock, quiet=True)

    def _connect(self):
        try:
            sock = self.connect_fn()
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.connected = True
            self.last_error = None
            self.log(f"{self.name_}: connected ({self.channel})")
            return sock
        except (OSError, link.LinkError, SpeakerError, adb_mod.AdbError) as exc:
            if str(exc) != self.last_error:      # say it once, not every half second
                self.log(f"{self.name_}: {exc}")
                self.last_error = str(exc)
            return None

    def _drop(self, sock, quiet=False):
        self.connected = False
        if not quiet:
            self.log(f"{self.name_}: connection lost, retrying")
        try:
            sock.close()
        except OSError:
            pass


# --- targets -------------------------------------------------------------------------------------------------
def usb_connector(adb, serial):
    def connect():
        port = adb.ensure_forward(serial, PCM_PORT, preferred_local=PCM_PORT)
        return socket.create_connection(("127.0.0.1", port), timeout=3)
    return connect


def wifi_connector(lk, host, port=PCM_PORT):
    """Open the speaker port once (`speakers open`); the key stays valid until `speakers close`, so
    reconnects reuse it. Only when the tablet refuses the key is a new one requested."""
    state = {"key": None}

    def attempt():
        sock = socket.create_connection((host, port), timeout=3)
        sock.sendall(handshake(state["key"]))
        return sock

    def connect():
        if state["key"] is None:
            state["key"] = extract_key(lk.action_or_raise("speakers", op="open"))
        try:
            return attempt()
        except OSError:
            state["key"] = extract_key(lk.action_or_raise("speakers", op="open"))
            return attempt()
    return connect


def resolve_targets(adb, wanted=None, overrides=None):
    """[(name, connector, link)] - explicit ids, or every tablet of ours (active one first)."""
    token = config.token()
    ready = adb.ready_serials() if adb.available() else []
    ids = list(wanted or [])
    if not ids:
        ours = adb_mod.find_tablets(adb) if ready else []
        active = config.selected_device()
        ids = sorted(ours, key=lambda s: (s != active, s))
        if not ids:
            ids = [_wifi_id(token)]
    names, connectors, links = [], {}, {}
    for ident in ids:
        if ident.startswith("wifi:"):
            ip = ident[5:]
            links[ident] = link.wifi_link(ip, token)
            connectors[ident] = wifi_connector(links[ident], ip)
        elif ident in ready:
            connectors[ident] = usb_connector(adb, ident)
            links[ident] = link.usb_link(adb, ident, token)
        else:
            raise SpeakerError(f"Tablet {ident} is not connected.")
        names.append(ident)
    channels = assign_channels(names, overrides)
    return [(name, connectors[name], links[name], channels[name]) for name in names]


def _wifi_id(token):
    found = link.remembered_wifi_link(token)
    if not found:
        raise SpeakerError("No tablet found. Connect it with USB or put it on the same Wi-Fi (tablet devices).")
    return "wifi:" + found.ip


# --- the streamer ----------------------------------------------------------------------------------------------
def pump(source_argv, sinks, stop_flag, log=print):
    """Read PCM from the capture process and fan it out; restart the capture if it dies."""
    while not stop_flag.is_set():
        try:
            proc = subprocess.Popen(source_argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
        except OSError as exc:
            raise SpeakerError(f"Could not start {source_argv[0]}: {exc}")
        carry = b""
        while not stop_flag.is_set():
            data = proc.stdout.read(CHUNK_BYTES)
            if not data:
                break
            data = carry + data
            usable = len(data) - len(data) % FRAME_BYTES
            carry = data[usable:]
            for sink in sinks:
                sink.push(data[:usable])
        proc.terminate()
        if not stop_flag.is_set():
            log("audio capture ended; restarting")
            stop_flag.wait(1)


def run_direct(wanted=None, overrides=None, volume=DEFAULT_VOLUME, log=print, adb=None, stop_flag=None):
    adb = adb or adb_mod.Adb()
    stop_flag = stop_flag or threading.Event()
    source = capture_command()
    targets = resolve_targets(adb, wanted, overrides)
    for name, _, lk, _ in targets:
        _set_volume(lk, volume)
    sinks = [Sink(name, channel, connect, log) for name, connect, _, channel in targets]
    for sink in sinks:
        sink.start()
    log("streaming to: " + ", ".join(f"{s.name_} ({s.channel})" for s in sinks))
    try:
        pump(source, sinks, stop_flag, log)
    finally:
        for sink in sinks:
            sink.stop()
        for _, _, lk, _ in targets:
            if lk.kind == "wifi":
                try:
                    lk.action("speakers", op="close")      # LAN clients refused again
                except link.LinkError:
                    pass


def _set_volume(lk, volume):
    if volume is None:
        return
    try:
        lk.action("volume", level=volume)
    except link.LinkError:
        pass


# --- background process management ------------------------------------------------------------------------------
def pidfile(kind="direct"):
    return config.path(f"speakers-{kind}.pid")


def _alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _read_pid(kind):
    try:
        pid = int(config.read_text(f"speakers-{kind}.pid"))
    except ValueError:
        return None
    return pid if _alive(pid) else None


def is_running():
    return bool(_read_pid("direct") or _read_pid("snapcast"))


def spawn(argv, kind):
    log = open(config.path(f"speakers-{kind}.log"), "ab")
    kwargs = {"stdin": subprocess.DEVNULL, "stdout": log, "stderr": log}
    if os.name == "nt":
        kwargs["creationflags"] = 0x00000008 | 0x00000200
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(argv, **kwargs)
    config.write_private(pidfile(kind), str(proc.pid) + "\n")
    return proc.pid


def start_background(passthrough=()):
    capture_command()  # fail early, with the install hint, before a process is spawned
    stop(quiet=True)
    spawn([sys.executable, paths.LAUNCHER, "speakers", "run", *passthrough], "direct")
    return "PC audio is streaming to the tablet speakers. Stop it with: tablet speakers stop"


def stop(quiet=False, adb=None):
    stopped = False
    snapcast_was_running = bool(_read_pid("snapcast"))
    for kind in ("direct", "snapcast"):
        pid = _read_pid(kind)
        if pid:
            try:
                os.kill(pid, signal.SIGTERM)
                stopped = True
            except OSError:
                pass
        try:
            os.remove(pidfile(kind))
        except OSError:
            pass
    if snapcast_was_running:
        _stop_snapclients(adb or adb_mod.Adb())
    return "" if quiet else ("Speakers stopped." if stopped else "Speakers were not running.")


def agent_action(op):
    try:
        if op == "start":
            return True, start_background()
        return True, stop() or "Speakers stopped."
    except SpeakerError as exc:
        return False, str(exc)


# --- snapcast mode -------------------------------------------------------------------------------------------------
def default_monitor():
    try:
        out = subprocess.run(["pactl", "list", "short", "sources"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             **compat.TEXT, timeout=5, stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.TimeoutExpired):
        return "@DEFAULT_SINK@.monitor"
    monitors = [line.split()[1] for line in out.splitlines() if ".monitor" in line and len(line.split()) > 1]
    return next((m for m in monitors if "speaker" in m.lower()), monitors[0] if monitors else "@DEFAULT_SINK@.monitor")


def snapserver_config():
    """The bundled snapserver.conf with this PC's sink and a private data directory."""
    with open(paths.data_path("snapserver.conf"), encoding="utf-8") as handle:
        text = handle.read()
    datadir = os.path.join(config.config_dir(), "snapcast")
    os.makedirs(datadir, exist_ok=True)
    text = re.sub(r"^datadir = .*$", f"datadir = {datadir}", text, flags=re.MULTILINE)
    sink = default_monitor().replace("@", "%40")
    text = re.sub(r"--target%20\S+?%20--raw", f"--target%20{sink}%20--raw", text)
    conf = config.path("snapserver.conf")
    config.write_private(conf, text)
    return conf


def start_snapcast(adb=None, say=print):
    adb = adb or adb_mod.Adb()
    server = shutil.which("snapserver")
    if not server:
        raise SpeakerError("snapserver is not installed (e.g. pacman -S snapcast / apt install snapserver).")
    stop(quiet=True, adb=adb)
    spawn([server, "-c", snapserver_config()], "snapcast")
    time.sleep(1)
    if not _read_pid("snapcast"):
        raise SpeakerError("snapserver stopped right away; see " + config.path("speakers-snapcast.log"))
    targets = resolve_targets(adb)
    host = devices.local_address() or "127.0.0.1"
    for index, (name, _, lk, _) in enumerate(targets):
        if index == 0:
            _start_snapclient(adb, name, lk, host)
        elif lk.serial:
            adb.shell(lk.serial, f"am start -n {SNAPCAST_APP}/.MainActivity")
            say(f"{name}: Snapcast app opened (right channel).")
        else:
            say(f"{name}: open the Snapcast app and connect to {host}.")
    return f"Snapserver running. Web control: http://{host}:1780"


def _start_snapclient(adb, name, lk, host):
    if lk.kind == "usb":
        adb.reverse(lk.serial, SNAP_PORT)
        address = "127.0.0.1"
    else:
        address = host
    lk.action("run", argv=["sh", "-c", SNAPCLIENT_SHELL % address])


def _stop_snapclients(adb):
    if not adb.available():
        return
    for serial in adb_mod.find_tablets(adb):
        adb.remove_reverse(serial, SNAP_PORT)
        adb.shell(serial, f"am force-stop {SNAPCAST_APP}")


# --- cava ---------------------------------------------------------------------------------------------------------------
def cava(say=print):
    if not shutil.which("cava"):
        raise SpeakerError("cava is not installed (e.g. pacman -S cava / apt install cava).")
    conf = config.path("cava.conf")
    if not os.path.exists(conf):
        shutil.copyfile(paths.data_path("cava.conf"), conf)
    say("Opening the CAVA spectrum (press q to quit)...")
    return subprocess.call(["cava", "-p", conf])


def status_text():
    lines = ["Direct stream: " + ("RUNNING (PCM s16le 44.1 kHz stereo)" if _read_pid("direct") else "off"),
             "Snapcast: " + ("RUNNING" if _read_pid("snapcast") else "off")]
    return "\n".join(lines)


def main_speakers(args, adb=None):
    action = args[0] if args else "status"
    rest = list(args[1:])
    if action in ("start", "on", "up", "restart", "run"):
        return _start(action, rest, adb)
    if action in ("stop", "off", "down"):
        print(stop(adb=adb))
    elif action in ("cava", "vis", "visualizer"):
        return cava()
    elif action == "status":
        print(status_text())
    elif action in ("config", "settings", "help"):
        print(f"Snapcast config: {config.path('snapserver.conf')}\nCAVA config: {config.path('cava.conf')}\n"
              "Usage: tablet speakers start [--snapcast] [--cava] [--tablet ID]... [--channel ID=left|right|both]... "
              "[--volume N] | stop | status | cava")
    else:
        print("Usage: tablet speakers start|stop|status|cava|config", file=sys.stderr)
        return 2
    return 0


def parse_start_args(rest):
    opts = {"snapcast": False, "cava": False, "tablets": [], "channels": {}, "volume": DEFAULT_VOLUME}
    it = iter(rest)
    for item in it:
        if item == "--snapcast":
            opts["snapcast"] = True
        elif item in ("--cava", "-c", "cava"):
            opts["cava"] = True
        elif item == "--tablet":
            opts["tablets"].append(next(it, ""))
        elif item == "--channel":
            name, _, channel = next(it, "").rpartition("=")
            opts["channels"][name] = channel
        elif item == "--volume":
            opts["volume"] = int(next(it, DEFAULT_VOLUME))
        else:
            raise SpeakerError(f"Unknown option: {item}")
    return opts


def _start(action, rest, adb):
    opts = parse_start_args(rest)
    if action == "run":                      # the detached worker
        run_direct(opts["tablets"], opts["channels"], opts["volume"], adb=adb)
        return 0
    if action == "restart":
        stop(quiet=True, adb=adb)
    if opts["snapcast"]:
        print(start_snapcast(adb))
    else:
        passthrough = []
        for name in opts["tablets"]:
            passthrough += ["--tablet", name]
        for name, channel in opts["channels"].items():
            passthrough += ["--channel", f"{name}={channel}"]
        passthrough += ["--volume", str(opts["volume"])]
        resolve_targets(adb or adb_mod.Adb(), opts["tablets"], opts["channels"])  # fail fast on bad ids / channels
        print(start_background(passthrough))
    return cava() if opts["cava"] else 0
