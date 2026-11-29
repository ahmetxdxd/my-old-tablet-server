"""Root access through `su`, and the Alpine chroot behind it.

The server always runs as the app user. Whether the tablet is rooted is a runtime question
(`available()`); privileged work goes through `run()`, work inside the Linux chroot through
`chroot_run()`. Every command is an argv list or a script string passed as ONE argument to
`su -c`; nothing is ever assembled from request text without quoting.
"""

import base64
import os
import shlex
import subprocess
import threading

from common import ANSI_ESCAPE, NeedsRoot

LINUX_ROOT = "/data/local/linux"
LOADER = LINUX_ROOT + "/lib/ld-musl-armhf.so.1"
BUSYBOX = LINUX_ROOT + "/bin/busybox"
ANDROID_PATH = "/sbin:/vendor/bin:/system/sbin:/system/bin:/system/xbin"
CHROOT_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
ANDROID_ENV_KEYS = ("BOOTCLASSPATH", "ANDROID_ASSETS", "ANDROID_STORAGE", "EXTERNAL_STORAGE", "LD_LIBRARY_PATH")
MAX_OUTPUT = 64 * 1024

_lock = threading.Lock()
_state = {"available": None, "env": None}


def _exec(command, timeout, mount_master=False):
    """Runs one command string as root. Returns (returncode, output). Tests replace this."""
    argv = ["su"] + (["--mount-master"] if mount_master else []) + ["-c", command]
    try:
        proc = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, "Timed out."
    except OSError as exc:
        return 127, str(exc)
    return proc.returncode, proc.stdout.decode("utf-8", "replace")


def available(refresh=False):
    """True when `su -c id` answers with uid=0. Cached: asking can pop up a permission dialog."""
    with _lock:
        if _state["available"] is None or refresh:
            code, output = _exec("id", 15)
            _state["available"] = code == 0 and "uid=0" in output
        return _state["available"]


def require():
    if not available():
        raise NeedsRoot()


def _zygote_pid():
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as fh:
                if fh.read().startswith(b"zygote"):
                    return pid
        except OSError:
            continue
    return None


def android_env():
    """Variables the Android tools (`am`, `pm`, `settings`) need, borrowed from zygote.

    Not from init: its environment is empty on KitKat, and without BOOTCLASSPATH `am` exits 0
    having done nothing. Only cached once zygote was found (Android may still be starting).
    """
    with _lock:
        if _state["env"] is not None:
            return dict(_state["env"])
    env = {}
    pid = _zygote_pid()
    if pid:
        code, output = _exec(f"cat /proc/{int(pid)}/environ", 10)
        if code == 0:
            for item in output.split("\0"):
                key, _, value = item.partition("=")
                if key in ANDROID_ENV_KEYS and value:
                    env[key] = value
    if "BOOTCLASSPATH" in env:
        with _lock:
            _state["env"] = dict(env)
    return env


def _prelude(extra_env):
    env = {"ANDROID_ROOT": "/system", "ANDROID_DATA": "/data", **android_env(), **(extra_env or {})}
    env.setdefault("LD_LIBRARY_PATH", "/vendor/lib:/system/lib:/lib")
    exports = " ".join(f"{key}={shlex.quote(str(value))}" for key, value in env.items())
    return f"export PATH={ANDROID_PATH}:$PATH {exports}\n"


def run(script, timeout=60, env=None, mount_master=False):
    """Runs a script string or an argv list as root. Returns (ok, output)."""
    require()
    body = shlex.join(script) if isinstance(script, (list, tuple)) else script
    command = _prelude(env) + body
    code, output = _exec(command, timeout, mount_master)
    if code != 0 and mount_master:  # a su without --mount-master: the same without it
        code, output = _exec(command, timeout, False)
    return code == 0, ANSI_ESCAPE.sub("", output)[-MAX_OUTPUT:].strip()


def chroot_command(argv):
    """The shell text that runs argv inside the chroot. The command travels base64-encoded, so no
    character in it can break out of the quoting (the same trick `tablet run` has always used)."""
    inner = f"export PATH={CHROOT_PATH} HOME=/root USER=root; {shlex.join(argv)}"
    encoded = base64.b64encode(inner.encode()).decode()
    return (f"L={LOADER}; B={BUSYBOX}; R={LINUX_ROOT}\n"
            "if [ -f $R/bin/bash ]; then SH=/bin/bash; else SH=/bin/sh; fi\n"
            f"CMD=$(echo {encoded} | $L $B base64 -d)\n"
            '$L $B chroot $R $SH -c "$CMD"')


def chroot_run(argv, timeout=60):
    if not argv or not all(isinstance(a, str) for a in argv):
        raise ValueError("argv must be a non-empty list of strings")
    return run(chroot_command(argv), timeout)
