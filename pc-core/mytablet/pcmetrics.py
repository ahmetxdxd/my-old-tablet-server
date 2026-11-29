"""Extra PC metrics for the tablet's widgets: GPU load and memory, and the round trip to a ping target.

GPU: NVIDIA through nvidia-smi (Linux and Windows), AMD through the amdgpu files in /sys. Intel and
others report nothing (the widget then says "No GPU data").
"""

import glob
import os
import re
import shutil
import subprocess
import sys
import threading
import time

from . import compat

IS_WINDOWS = os.name == "nt"
NO_WINDOW = 0x08000000 if IS_WINDOWS else 0
HOST_RE = re.compile(r"^[A-Za-z0-9.\-:]{1,253}$")


def _read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _nvidia():
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "--query-gpu=name,utilization.gpu,temperature.gpu,memory.used,memory.total",
                              "--format=csv,noheader,nounits"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **compat.TEXT,
                             timeout=4, creationflags=NO_WINDOW).stdout.strip().splitlines()
    except (OSError, subprocess.TimeoutExpired):
        return None
    if not out:
        return None
    parts = [p.strip() for p in out[0].split(",")]
    if len(parts) < 5:
        return None

    def num(x):
        try:
            return float(x)
        except ValueError:
            return None
    used, total = num(parts[3]), num(parts[4])
    return {"name": parts[0][:40], "percent": num(parts[1]), "temp": num(parts[2]),
            "mem_used": used * 1048576 if used is not None else None, "mem_total": total * 1048576 if total is not None else None}


def _amd():
    for card in sorted(glob.glob("/sys/class/drm/card[0-9]/device")):
        busy = _read(card + "/gpu_busy_percent")
        if not busy.isdigit():
            continue
        temp = None
        for hw in glob.glob(card + "/hwmon/hwmon*/temp1_input"):
            raw = _read(hw)
            if raw.lstrip("-").isdigit():
                temp = int(raw) / 1000
        used, total = _read(card + "/mem_info_vram_used"), _read(card + "/mem_info_vram_total")
        name = _read(card + "/product_name") or "AMD GPU"
        return {"name": name[:40], "percent": float(busy), "temp": temp,
                "mem_used": int(used) if used.isdigit() else None, "mem_total": int(total) if total.isdigit() else None}
    return None


class GpuSampler:
    """nvidia-smi costs ~50 ms: sampled at most every 3 s, only while somebody looks."""

    def __init__(self):
        self.lock = threading.Lock()
        self.data = None
        self.history = []
        self.when = 0.0
        self.kind = None      # "nvidia", "amd" or "none", found on first use

    def get(self):
        with self.lock:
            if time.time() - self.when < 3:
                return self.data
            self.when = time.time()
            data = None
            if self.kind in (None, "nvidia"):
                data = _nvidia()
                if data:
                    self.kind = "nvidia"
            if data is None and self.kind in (None, "amd") and sys.platform.startswith("linux"):
                data = _amd()
                if data:
                    self.kind = "amd"
            if self.kind is None and data is None:
                self.kind = "none"
            if data and data.get("percent") is not None:
                self.history = (self.history + [data["percent"]])[-60:]
                data["history"] = list(self.history)
            self.data = data
            return data


GPU = GpuSampler()


def ping_once(host, timeout=1.0):
    """Round trip in ms, or None. Uses the system ping (no raw sockets, no admin rights)."""
    if not HOST_RE.match(str(host or "")):
        return None
    exe = shutil.which("ping")
    if not exe:
        return None
    argv = [exe, "-n", "1", "-w", str(int(timeout * 1000)), host] if IS_WINDOWS else [exe, "-c", "1", "-W", str(max(1, int(timeout))), host]
    try:
        out = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **compat.TEXT, timeout=timeout + 2,
                             creationflags=NO_WINDOW).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    found = re.search(r"[=<]\s*([\d.,]+)\s*ms", out)      # "time=14.2 ms" in any language
    return float(found.group(1).replace(",", ".")) if found else None


class PingSampler:
    def __init__(self):
        self.lock = threading.Lock()
        self.result = None
        self.when = 0.0
        self.busy = False

    def get(self, host):
        """The last result at once; a new ping runs in the background at most every 10 s."""
        with self.lock:
            stale = time.time() - self.when > 10 and not self.busy
            if stale:
                self.busy = True
                self.when = time.time()
        if stale:
            def work():
                ms = ping_once(host)
                with self.lock:
                    self.result = {"host": host, "ms": ms}
                    self.busy = False
            threading.Thread(target=work, daemon=True).start()
        return self.result


PING = PingSampler()
