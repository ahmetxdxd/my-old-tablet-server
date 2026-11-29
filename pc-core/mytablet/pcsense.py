"""What the PC is doing right now, for rules: the app in front, microphone and camera in use.

Each check is cheap, needs no extra packages and answers None when this PC cannot tell (for example
the app in front on a Wayland desktop without xdotool), so a rule never fires on a guess.
"""

import glob
import os
import shutil
import subprocess
import sys

from . import compat

IS_WINDOWS = sys.platform == "win32"


def _run(argv, timeout=3):
    try:
        out = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **compat.TEXT, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


# -- the app in front -------------------------------------------------------------------------------
def foreground_app():
    """Lower-case process name of the focused window ("firefox", "blender"), or None if unknown."""
    return _windows_foreground() if IS_WINDOWS else _linux_foreground()


def _linux_foreground():
    for tool in ("xdotool", "kdotool"):
        if shutil.which(tool):
            pid = _run([tool, "getactivewindow", "getwindowpid"])
            if pid and pid.isdigit():
                return _comm(pid)
    return None


def _comm(pid):
    try:
        with open(f"/proc/{pid}/comm", encoding="utf-8") as fh:
            return fh.read().strip().lower() or None
    except OSError:
        return None


def _windows_foreground():
    import ctypes
    from ctypes import wintypes
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    handle = kernel32.OpenProcess(0x1000, False, pid.value)          # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        size = wintypes.DWORD(260)
        buf = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return None
        name = os.path.basename(buf.value).lower()
        return name[:-4] if name.endswith(".exe") else name
    finally:
        kernel32.CloseHandle(handle)


# -- microphone and camera --------------------------------------------------------------------------
def mic_in_use(root="/proc/asound"):
    """True while any capture device records (ALSA, which PipeWire and PulseAudio sit on)."""
    if IS_WINDOWS:
        return _windows_capability("microphone")
    found = False
    for path in glob.glob(os.path.join(root, "card*", "pcm*c", "sub*", "status")):
        found = True
        try:
            with open(path, encoding="utf-8") as fh:
                if "RUNNING" in fh.read():
                    return True
        except OSError:
            continue
    return False if found or os.path.isdir(root) else None


def camera_in_use(proc="/proc", devices="/dev/video*"):
    """True while any process of this user holds a /dev/video* device open."""
    if IS_WINDOWS:
        return _windows_capability("webcam")
    if not glob.glob(devices):
        return False
    for fd_dir in glob.glob(os.path.join(proc, "[0-9]*", "fd")):
        try:
            names = os.listdir(fd_dir)
        except OSError:          # other users' processes
            continue
        for name in names:
            try:
                if os.readlink(os.path.join(fd_dir, name)).startswith("/dev/video"):
                    return True
            except OSError:
                continue
    return False


def _windows_capability(kind):
    """Windows 10+ records each app's last use; a stop time of 0 means it is using the device now."""
    import winreg
    base = rf"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\{kind}"
    try:
        root = winreg.OpenKey(winreg.HKEY_CURRENT_USER, base)
    except OSError:
        return None

    def busy(key):
        i = 0
        while True:
            try:
                name = winreg.EnumKey(key, i)
            except OSError:
                return False
            i += 1
            try:
                with winreg.OpenKey(key, name) as sub:
                    if name == "NonPackaged" and busy(sub):
                        return True
                    stop, _ = winreg.QueryValueEx(sub, "LastUsedTimeStop")
                    if stop == 0:
                        return True
            except OSError:
                continue
    with root:
        return busy(root)
