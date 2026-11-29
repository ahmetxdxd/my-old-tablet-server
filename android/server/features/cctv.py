"""CCTV: the app's CctvService records; listing, cleaning and logs are plain file work here."""

import os

import bridge
from common import choice_arg, int_arg, tail

CCTV_DIR = "/sdcard/CCTV"
LOG_FILE = os.path.join(CCTV_DIR, "cctv.log")
DEFAULT_MAX_GB = 5
DEFAULT_SEGMENT_MIN = 10
OPS = {"start", "stop", "status", "list", "clean", "logs"}


def _recordings():
    try:
        names = sorted(n for n in os.listdir(CCTV_DIR) if n.endswith(".mp4"))
    except OSError:
        return []
    return [(n, os.path.getsize(os.path.join(CCTV_DIR, n))) for n in names]


def _mb(size):
    return round(size / 1048576, 1)


def listing():
    files = _recordings()
    if not files:
        return True, "No recordings found.", {"files": []}
    lines = [f"{name} ({_mb(size)} MB)" for name, size in files]
    return True, "\n".join(lines), {"files": [{"name": n, "mb": _mb(s)} for n, s in files]}


def clean():
    removed = 0
    for name, _size in _recordings():
        try:
            os.remove(os.path.join(CCTV_DIR, name))
            removed += 1
        except OSError:
            pass
    return True, f"{removed} recording(s) deleted."


def logs():
    try:
        with open(LOG_FILE, encoding="utf-8", errors="replace") as fh:
            return True, tail("".join(fh.readlines()[-30:]), 6000) or "No logs available."
    except OSError:
        return True, "No logs available."


def status():
    ok, text = bridge.send("cctv", "status")
    files = _recordings()
    used = _mb(sum(size for _n, size in files))
    state = text.split()[0] if ok and text else "unknown"
    recording = state == "recording"
    message = f"{'Recording' if recording else 'Stopped'}: {len(files)} file(s), {used} MB used in {CCTV_DIR}."
    return ok, message if ok else text, {"recording": recording, "files": len(files), "used_mb": used}


def cctv(body):
    op = choice_arg(body, "op", OPS)
    if op == "start":
        max_gb = int_arg(body, "max_gb", 1, 1000, DEFAULT_MAX_GB)
        seg_min = int_arg(body, "seg_min", 1, 240, DEFAULT_SEGMENT_MIN)
        ok, text = bridge.send("cctv", f"start {max_gb} {seg_min}")
        return ok, f"Recording to {CCTV_DIR}: {max_gb} GB quota, {seg_min} minute files." if ok else text
    if op == "stop":
        ok, text = bridge.send("cctv", "stop")
        return ok, "Recording stopped. Videos stay in " + CCTV_DIR if ok else text
    return {"status": status, "list": listing, "clean": clean, "logs": logs}[op]()
