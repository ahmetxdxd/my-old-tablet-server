"""Windows metrics and actions for the PC agent, with ctypes only (no psutil, no pywin32).

Everything here is called only when os.name == "nt". The shapes match agent.collect_status() on Linux,
so the tablet's widgets do not care which system the PC runs.
"""

import ctypes
import os
import re
import string
import subprocess
import time
from ctypes import wintypes

from . import compat

kernel32 = ctypes.windll.kernel32 if os.name == "nt" else None
user32 = ctypes.windll.user32 if os.name == "nt" else None
psapi = ctypes.windll.psapi if os.name == "nt" else None
NO_WINDOW = 0x08000000


class FILETIME(ctypes.Structure):
    _fields_ = [("low", wintypes.DWORD), ("high", wintypes.DWORD)]


def _ft(ft):
    return (ft.high << 32) | ft.low


class MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD), ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


class SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte), ("BatteryLifePercent", ctypes.c_ubyte),
                ("SystemStatusFlag", ctypes.c_ubyte), ("BatteryLifeTime", wintypes.DWORD), ("BatteryFullLifeTime", wintypes.DWORD)]


class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD), ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t), ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t), ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t), ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t)]


# --------------------------------------------------------------------------------------------------
# Metrics
# --------------------------------------------------------------------------------------------------
def cpu_times():
    idle, kernel, user = FILETIME(), FILETIME(), FILETIME()
    kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user))
    # kernel time includes idle time
    return _ft(kernel) + _ft(user), _ft(idle)


def memory():
    st = MEMORYSTATUSEX()
    st.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    kernel32.GlobalMemoryStatusEx(ctypes.byref(st))
    swap_total = max(0, st.ullTotalPageFile - st.ullTotalPhys)
    swap_used = max(0, (st.ullTotalPageFile - st.ullAvailPageFile) - (st.ullTotalPhys - st.ullAvailPhys))
    return {"total": st.ullTotalPhys, "used": st.ullTotalPhys - st.ullAvailPhys, "swap_total": swap_total, "swap_used": swap_used}


def uptime():
    kernel32.GetTickCount64.restype = ctypes.c_ulonglong
    return int(kernel32.GetTickCount64() // 1000)


def disks():
    out = []
    mask = kernel32.GetLogicalDrives()
    for i, letter in enumerate(string.ascii_uppercase):
        if not mask & (1 << i):
            continue
        root = letter + ":\\"
        if kernel32.GetDriveTypeW(ctypes.c_wchar_p(root)) != 3:      # DRIVE_FIXED
            continue
        free, total = ctypes.c_ulonglong(), ctypes.c_ulonglong()
        if kernel32.GetDiskFreeSpaceExW(ctypes.c_wchar_p(root), None, ctypes.byref(total), ctypes.byref(free)):
            out.append({"mount": letter + ":", "total": total.value, "used": total.value - free.value})
    return out[:4]


def battery():
    st = SYSTEM_POWER_STATUS()
    if not kernel32.GetSystemPowerStatus(ctypes.byref(st)) or st.BatteryFlag == 128 or st.BatteryLifePercent == 255:
        return None
    status = "Charging" if st.BatteryFlag & 8 else "Full" if st.ACLineStatus == 1 else "Discharging"
    return {"percent": int(st.BatteryLifePercent), "status": status}


def net_bytes():
    """Total received/sent bytes from `netstat -e` (no admin rights, no extra modules)."""
    try:
        out = subprocess.run(["netstat", "-e"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **compat.TEXT, timeout=4,
                             creationflags=NO_WINDOW).stdout
    except (OSError, subprocess.TimeoutExpired):
        return 0, 0
    for line in out.splitlines():
        numbers = re.findall(r"\d+", line)
        if len(numbers) >= 2 and re.match(r"^\s*\D+\s+\d+\s+\d+\s*$", line) and not line.strip().lower().startswith(("unicast", "non")):
            return int(numbers[0]), int(numbers[1])
    return 0, 0


def os_name():
    try:
        out = subprocess.run(["cmd", "/c", "ver"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **compat.TEXT, timeout=4,
                             creationflags=NO_WINDOW).stdout.strip()
        return out or "Windows"
    except (OSError, subprocess.TimeoutExpired):
        return "Windows"


class ProcessSampler:
    """CPU share per process between two calls (GetProcessTimes), like the Linux /proc scan."""

    def __init__(self):
        self.prev = {}
        self.prev_time = None
        self.cpus = os.cpu_count() or 1

    def sample(self, count=8):
        now = time.time()
        pids = (wintypes.DWORD * 4096)()
        needed = wintypes.DWORD()
        if not psapi.EnumProcesses(ctypes.byref(pids), ctypes.sizeof(pids), ctypes.byref(needed)):
            return []
        total_mem = memory()["total"] or 1
        current, top = {}, []
        for pid in pids[:needed.value // ctypes.sizeof(wintypes.DWORD)]:
            if not pid:
                continue
            handle = kernel32.OpenProcess(0x1000 | 0x0010, False, pid)     # QUERY_LIMITED_INFORMATION | VM_READ
            if not handle:
                continue
            try:
                c, e, k, u = FILETIME(), FILETIME(), FILETIME(), FILETIME()
                if not kernel32.GetProcessTimes(handle, ctypes.byref(c), ctypes.byref(e), ctypes.byref(k), ctypes.byref(u)):
                    continue
                busy = _ft(k) + _ft(u)
                current[pid] = busy
                name_buf = ctypes.create_unicode_buffer(260)
                size = wintypes.DWORD(260)
                name = ""
                if kernel32.QueryFullProcessImageNameW(handle, 0, name_buf, ctypes.byref(size)):
                    name = os.path.basename(name_buf.value)
                counters = PROCESS_MEMORY_COUNTERS()
                counters.cb = ctypes.sizeof(counters)
                psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb)
                prev = self.prev.get(pid)
                if prev is not None and self.prev_time:
                    pct = (busy - prev) / 1e7 / (now - self.prev_time) * 100.0 / self.cpus
                    top.append({"pid": int(pid), "name": (name or str(pid))[:24], "cpu": round(max(0.0, pct), 1),
                                "mem": round(counters.WorkingSetSize / total_mem * 100, 1)})
            finally:
                kernel32.CloseHandle(handle)
        self.prev, self.prev_time = current, now
        top.sort(key=lambda p: p["cpu"], reverse=True)
        return top[:count]


# --------------------------------------------------------------------------------------------------
# Actions
# --------------------------------------------------------------------------------------------------
VK = {"media_play_pause": 0xB3, "media_next": 0xB0, "media_previous": 0xB1, "media_stop": 0xB2,
      "volume_mute": 0xAD, "volume_down": 0xAE, "volume_up": 0xAF}
KEY_NAMES = {"ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B, "super": 0x5B, "meta": 0x5B,
             "enter": 0x0D, "return": 0x0D, "esc": 0x1B, "escape": 0x1B, "tab": 0x09, "space": 0x20, "backspace": 0x08,
             "delete": 0x2E, "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22, "left": 0x25, "up": 0x26,
             "right": 0x27, "down": 0x28, "printscreen": 0x2C, "insert": 0x2D}
KEY_NAMES.update({"f%d" % n: 0x6F + n for n in range(1, 13)})


def tap(vk):
    user32.keybd_event(vk, 0, 0, 0)
    user32.keybd_event(vk, 0, 2, 0)        # KEYEVENTF_KEYUP


def media(action):
    tap(VK[action])
    return True, "Done."


def volume_set(level):
    # Without COM there is no direct "set to N%": walk to zero, then up in 2% steps
    for _ in range(50):
        tap(VK["volume_down"])
    for _ in range(int(level) // 2):
        tap(VK["volume_up"])
    return True, f"Volume about {int(level) // 2 * 2}%."


def send_keys(keys):
    codes = []
    for key in keys:
        if key in KEY_NAMES:
            codes.append(KEY_NAMES[key])
        elif len(key) == 1 and key.isalnum():
            codes.append(ord(key.upper()))
        else:
            return False, f"Unknown key: {key}"
    for code in codes:
        user32.keybd_event(code, 0, 0, 0)
    for code in reversed(codes):
        user32.keybd_event(code, 0, 2, 0)
    return True, "Keys sent."


def lock():
    return bool(user32.LockWorkStation()), "Locked."


def screen_off():
    user32.SendMessageW(0xFFFF, 0x0112, 0xF170, 2)      # HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, off
    return True, "Screen off."


def suspend():
    ok = ctypes.windll.powrprof.SetSuspendState(False, False, False)
    return bool(ok), "Going to sleep."


def power(command):
    flag = {"poweroff": "/s", "reboot": "/r"}[command]
    subprocess.Popen(["shutdown", flag, "/t", "5"], creationflags=NO_WINDOW)
    return True, "In 5 seconds."


def kill(pid):
    handle = kernel32.OpenProcess(0x0001, False, int(pid))      # PROCESS_TERMINATE
    if not handle:
        return False, "That process cannot be ended (gone, or it needs administrator rights)."
    try:
        return bool(kernel32.TerminateProcess(handle, 1)), "Process ended."
    finally:
        kernel32.CloseHandle(handle)


def notify(title, message):
    script = ("[void][System.Reflection.Assembly]::LoadWithPartialName('System.Windows.Forms');"
              "$n=New-Object System.Windows.Forms.NotifyIcon;$n.Icon=[System.Drawing.SystemIcons]::Information;"
              "$n.Visible=$true;$n.ShowBalloonTip(6000,$env:MTS_TITLE,$env:MTS_MESSAGE,'Info');Start-Sleep 7;$n.Dispose()")
    env = dict(os.environ, MTS_TITLE=title, MTS_MESSAGE=message)
    subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", script], env=env, creationflags=NO_WINDOW)
    return True, "Shown on the PC."
