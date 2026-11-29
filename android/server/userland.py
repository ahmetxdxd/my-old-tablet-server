"""Linux without root: Alpine in the app's own folder, run through proot.

proot runs programs with the paths of a root filesystem swapped in, so Alpine's tools work
inside an ordinary app. `-0` makes them believe they are root. The build in
android/store/runtime/proot carries two fixes for old tablets: exec failures on ARM kernels
before 3.15, and the chroot that sshd's privilege separation asks for.

What is set up here: the root filesystem, DNS, the Android groups the app belongs to (unknown
groups make musl ask a daemon that does not exist), an SSH server on a port above 1024 and the
PC's key. Everything lives in the app's private folder, so removing it is deleting one folder.
"""

import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import tarfile
import threading
import time

import config
import store
from common import ActionError, port_open

DEFAULT_PORT = 8022
GUEST_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
PACKAGES = ("openssh-server", "bash", "tmux", "nano")
PACKAGE_DROP = "linux-packages"          # under DROP_DIR: Alpine packages the PC brought over USB
PROOT_DROP = "proot-armv7"
APK_TIMEOUT = 900
RUN_OUTPUT_MAX = 64 * 1024
START_WAIT = 20
_lock = threading.Lock()
_state = {"sshd": None}


# -- where things are --------------------------------------------------------------------
def base():
    return config.private_dir("linux")


def rootfs():
    return os.path.join(base(), "rootfs")


def tmp_dir():
    path = os.path.join(base(), "tmp")
    os.makedirs(path, mode=0o700, exist_ok=True)
    return path


def proot_path():
    return os.path.join(base(), "proot")


def guest(*parts):
    return os.path.join(rootfs(), *parts)


def installed():
    return os.path.isfile(guest("bin", "busybox")) and os.access(proot_path(), os.X_OK)


def has_sshd():
    return os.path.isfile(guest("usr", "sbin", "sshd"))


def port():
    import tools
    try:
        wanted = int(tools.values("linux").get("ssh_port") or DEFAULT_PORT)
    except (TypeError, ValueError):
        wanted = DEFAULT_PORT
    return wanted if 1024 <= wanted <= 65535 else DEFAULT_PORT      # an app cannot listen below 1024


def _pid_file():
    return os.path.join(base(), "sshd.pid")


def _is_our_proot(program):
    """Android names the app's folder /data/user/0/... after a boot and /data/data/... in a process started
    over adb: the same file under two names."""
    program = os.fsdecode(program)
    if program == proot_path():
        return True
    try:
        return os.path.basename(program) == os.path.basename(proot_path()) and os.path.samefile(program, proot_path())
    except OSError:
        return False


def _server_pid():
    """The proot that runs sshd. It outlives a restart of this server (own session), so it is kept in a file."""
    try:
        with open(_pid_file(), encoding="utf-8") as fh:
            pid = int(fh.read().strip())
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            if not _is_our_proot(fh.read().split(b"\0")[0]):
                return None                  # that pid belongs to something else now
        return pid
    except (OSError, ValueError):
        return None


def running():
    return bool(_server_pid() and port_open("127.0.0.1", port()))


def info():
    present = installed()
    ssh = present and running()
    return {"installed": present, "running": ssh, "ssh": ssh, "mode": "proot", "port": port(),
            "packages": present and has_sshd(), "password": _password() if present and not _has_key() else ""}


# -- running things inside ---------------------------------------------------------------
def _binds():
    binds = ["/dev", "/proc", "/sys", "/proc/self/fd:/dev/fd"]
    storage = os.path.realpath("/sdcard")          # a symlink on Android; proot binds the real folder
    if os.path.isdir(storage):
        binds.append(storage + ":/sdcard")
    return binds


def command(argv, workdir="/root"):
    """The host argv that runs `argv` inside, with a clean environment (Android's PATH means nothing there)."""
    out = [proot_path(), "-0", "-r", rootfs(), "-w", workdir]
    for bind in _binds():
        out += ["-b", bind]
    return out + ["/usr/bin/env", "-i", "HOME=/root", "USER=root", "LOGNAME=root", "PATH=" + GUEST_PATH,
                  "TERM=xterm-256color", "LANG=C.UTF-8", "TMPDIR=/tmp"] + list(argv)


def host_env():
    return {"PROOT_TMP_DIR": tmp_dir(), "PATH": os.environ.get("PATH", "/system/bin"),
            "ANDROID_ROOT": os.environ.get("ANDROID_ROOT", "/system")}


def run(argv, timeout=60):
    """-> (ok, output): argv run inside, stdout and stderr together."""
    if not installed():
        raise ActionError("Linux is not installed.")
    try:
        done = subprocess.run(command(argv), env=host_env(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, timeout=timeout, start_new_session=True)
    except subprocess.TimeoutExpired as exc:
        return False, ((exc.output or b"").decode("utf-8", "replace") + "\n(timed out)")[-RUN_OUTPUT_MAX:]
    except OSError as exc:
        return False, f"proot could not start: {exc}"
    text = done.stdout.decode("utf-8", "replace")[-RUN_OUTPUT_MAX:]
    return done.returncode == 0, _without_proot_notes(text)


def _without_proot_notes(text):
    return "\n".join(line for line in text.splitlines() if not line.startswith("proot info:"))


def shell(script, timeout=60):
    return run(["/bin/sh", "-c", script], timeout)


# -- setting up --------------------------------------------------------------------------
def _runtime_file(index, dropped_name, progress):
    """A file of the catalog's Linux item: dropped by the PC, else downloaded and checked."""
    try:
        entry = store.find_item("rootfs")["files"][index]
    except (KeyError, IndexError):
        raise ActionError("The store catalog does not list the Linux files. Update the app with: tablet update")
    dropped = os.path.join(config.DROP_DIR, dropped_name)
    if os.path.isfile(dropped) and store.sha256_of(dropped) == entry["sha256"]:
        return dropped
    folder = os.path.join(config.DROP_DIR, "downloads")
    os.makedirs(folder, exist_ok=True)
    dest = os.path.join(folder, os.path.basename(entry["path"]))
    if not (os.path.isfile(dest) and store.sha256_of(dest) == entry["sha256"]):
        name = os.path.basename(entry["path"])
        progress(f"Downloading {name}")
        base_url = store.REPO_RAW.format(ref=store.load_catalog().get("ref", "main"))
        try:
            store.fetch(base_url + entry["path"], dest, entry["sha256"],
                        lambda done, total: progress(f"Downloading {name} {done * 100 // total}%"))
        except ValueError as exc:
            raise ActionError(f"{exc}. Plug the tablet into the PC and run: tablet linux install") from None
    return dest


def refresh_proot():
    """After an app update the catalog may list a newer proot: take it when the PC dropped it (no download)."""
    try:
        wanted = store.find_item("rootfs")["files"][1]["sha256"]
    except (KeyError, IndexError):
        return False
    if os.path.isfile(proot_path()) and store.sha256_of(proot_path()) == wanted:
        return False
    for candidate in (os.path.join(config.DROP_DIR, PROOT_DROP), os.path.join(config.DROP_DIR, "downloads", PROOT_DROP)):
        if os.path.isfile(candidate) and store.sha256_of(candidate) == wanted:
            shutil.copy(candidate, proot_path() + ".new")
            os.chmod(proot_path() + ".new", 0o700)
            os.replace(proot_path() + ".new", proot_path())
            return True
    return False


def _extract(tarball, into):
    busybox = os.path.join(config.FILES_DIR, "busybox") if config.FILES_DIR else ""
    os.makedirs(into, exist_ok=True)
    if busybox and os.access(busybox, os.X_OK):
        done = subprocess.run([busybox, "tar", "-xzf", tarball, "-C", into], stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, timeout=600)
        if done.returncode != 0:
            raise ActionError("Unpacking the root filesystem failed: " + done.stdout.decode("utf-8", "replace")[-200:])
        return
    with tarfile.open(tarball) as tar:          # a checksummed file of ours; links stay inside the folder
        tar.extractall(into, filter="tar")


def _append_missing(path, lines, key_index):
    """Adds lines whose first field (name) or `key_index` field (number) is not in the file yet."""
    try:
        with open(path, encoding="utf-8") as fh:
            current = fh.read()
    except OSError:
        current = ""
    names = {line.split(":")[0] for line in current.splitlines()}
    numbers = {line.split(":")[key_index] for line in current.splitlines() if line.count(":") >= key_index}
    extra = [line for line in lines if line.split(":")[0] not in names and line.split(":")[key_index] not in numbers]
    if extra:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(("" if current.endswith("\n") or not current else "\n") + "\n".join(extra) + "\n")


def dns_servers():
    found = [s for s in os.environ.get("TABLET_DNS", "").split(",") if re.match(r"^[0-9a-fA-F:.]{3,45}$", s)]
    return found + [s for s in ("1.1.1.1", "8.8.8.8") if s not in found]


def configure_rootfs():
    """The parts of the root filesystem that must match this tablet. Safe to run again."""
    with open(guest("etc", "resolv.conf"), "w", encoding="utf-8") as fh:
        fh.write("".join(f"nameserver {s}\n" for s in dns_servers()))
    with open(guest("etc", "hosts"), "w", encoding="utf-8") as fh:
        fh.write("127.0.0.1 localhost\n::1 localhost ip6-localhost\n")
    gids = sorted(set(os.getgroups()) | {os.getgid()})
    _append_missing(guest("etc", "group"), [f"aid_{g}:x:{g}:root" for g in gids], 2)
    uid = os.getuid()
    _append_missing(guest("etc", "passwd"), [f"aid_{uid}:x:{uid}:{os.getgid()}::/root:/bin/sh"], 2)
    for folder in ("root/.ssh", "run", "tmp", "var/empty"):
        os.makedirs(guest(*folder.split("/")), exist_ok=True)
    os.chmod(guest("root", ".ssh"), 0o700)
    os.chmod(guest("tmp"), 0o1777)
    with open(guest("etc", "motd"), "w", encoding="utf-8") as fh:
        fh.write("Alpine Linux on My Tablet Server (no root: proot).\n"
                 "Install software with: apk add <name>   Search: apk search <word>\n")
    profile = guest("etc", "profile.d", "tablet.sh")
    os.makedirs(os.path.dirname(profile), exist_ok=True)
    with open(profile, "w", encoding="utf-8") as fh:
        fh.write("export PS1='\\u@tablet:\\w\\$ '\n")


def install_packages(progress):
    """apk add the base packages: the files the PC dropped (USB), else from Alpine (Wi-Fi)."""
    dropped = os.path.join(config.DROP_DIR, PACKAGE_DROP)
    files = sorted(n for n in os.listdir(dropped) if n.endswith(".apk")) if os.path.isdir(dropped) else []
    if files:
        progress(f"Installing {len(files)} packages the PC sent")
        staging = guest("tmp", "packages")
        shutil.rmtree(staging, ignore_errors=True)
        os.makedirs(staging)
        for name in files:
            shutil.copy(os.path.join(dropped, name), os.path.join(staging, name))
        # apk checks each package's signature against /etc/apk/keys before installing it
        ok, out = run(["/sbin/apk", "add", "--no-network", "--no-cache"] + ["/tmp/packages/" + n for n in files],
                      APK_TIMEOUT)
        shutil.rmtree(staging, ignore_errors=True)
        if ok:
            shutil.rmtree(dropped, ignore_errors=True)
    else:
        progress("Downloading the packages from Alpine")
        ok, out = run(["/sbin/apk", "add", "--no-cache"] + list(PACKAGES), APK_TIMEOUT)
    if not ok:
        raise ActionError("Installing the packages failed: " + out.strip()[-240:] +
                          "\nConnect the tablet to Wi-Fi, or plug it into the PC and run: tablet linux install")
    if os.path.isfile(guest("bin", "bash")):
        shell("sed -i 's#^root:\\([^:]*\\):0:0:\\([^:]*\\):/root:/bin/sh$#root:\\1:0:0:\\2:/root:/bin/bash#' /etc/passwd")
    ok, out = run(["/usr/bin/ssh-keygen", "-A"], 300)
    if not ok:
        raise ActionError("Making the SSH host keys failed: " + out.strip()[-200:])


def _has_key():
    try:
        with open(guest("root", ".ssh", "authorized_keys"), encoding="utf-8") as fh:
            return any(line.strip() and not line.startswith("#") for line in fh)
    except OSError:
        return False


def _password():
    try:
        with open(os.path.join(base(), "root_password"), encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def write_sshd_config():
    """Key-only when the PC's key is there; otherwise a random password, shown on the tablet's Linux card."""
    keyed = _has_key()
    lines = [f"Port {port()}", "HostKey /etc/ssh/ssh_host_ed25519_key", "HostKey /etc/ssh/ssh_host_rsa_key",
             "PermitRootLogin " + ("prohibit-password" if keyed else "yes"),
             "PasswordAuthentication " + ("no" if keyed else "yes"), "KbdInteractiveAuthentication no",
             "AuthorizedKeysFile .ssh/authorized_keys",
             "StrictModes no",          # file owners are the app's own user, which proot shows as root
             "PidFile /run/sshd.pid", "PrintMotd yes", "Subsystem sftp internal-sftp"]
    with open(guest("etc", "ssh", "sshd_config"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    if not keyed and not _password():
        password = secrets.token_urlsafe(12)
        ok, out = shell(f"echo 'root:{password}' | chpasswd")
        if not ok:
            raise ActionError("Setting the root password failed: " + out.strip()[-200:])
        fd = os.open(os.path.join(base(), "root_password"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(password + "\n")
    elif keyed and _password():
        shell("passwd -l root >/dev/null 2>&1")
        os.remove(os.path.join(base(), "root_password"))


def add_key(key):
    keys = guest("root", ".ssh", "authorized_keys")
    try:
        with open(keys, encoding="utf-8") as fh:
            current = fh.read()
    except OSError:
        current = ""
    if key not in current.splitlines():
        with open(keys, "a", encoding="utf-8") as fh:
            fh.write(("" if current.endswith("\n") or not current else "\n") + key + "\n")
    os.chmod(keys, 0o600)


def install(progress, key=""):
    """Root filesystem, packages, SSH. Returns the message for the job.

    When an earlier try stopped at the packages (no Wi-Fi, no PC), this carries on from there."""
    if installed() and has_sshd():
        raise ActionError("Linux is already installed. Remove it first to start over.")
    if not installed():
        progress("Getting proot")
        shutil.rmtree(rootfs(), ignore_errors=True)
        shutil.copy(_runtime_file(1, PROOT_DROP, progress), proot_path())
        os.chmod(proot_path(), 0o700)
        progress("Getting the root filesystem")
        tarball = _runtime_file(0, "rootfs.tar.gz", progress)
        progress("Unpacking Linux")
        _extract(tarball, rootfs())
    configure_rootfs()
    if key:
        add_key(key)
    ok, out = shell("true", 60)
    if not ok:
        raise ActionError("proot does not run on this tablet: " + out.strip()[-200:])
    install_packages(progress)
    write_sshd_config()
    config.update_config(linux_autostart=True)
    progress("Starting SSH")
    started, message = start()
    login = "key-only SSH" if _has_key() else "SSH password shown on the Linux card"
    return f"Linux installed ({login}, port {port()})." + ("" if started else " " + message)


# -- the SSH server ----------------------------------------------------------------------
def start():
    if not installed():
        raise ActionError("Linux is not installed.")
    if not has_sshd():
        raise ActionError("The SSH server is not installed yet. Plug the tablet into the PC and run: tablet linux install")
    with _lock:
        if running():
            return True, "Linux is already running."
        _stop_locked()
        refresh_proot()
        configure_rootfs()           # DNS may have changed since the last start
        write_sshd_config()
        log = open(os.path.join(base(), "sshd.log"), "ab")
        try:
            _state["sshd"] = subprocess.Popen(command(["/usr/sbin/sshd", "-D", "-e"]), env=host_env(),
                                              stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                              start_new_session=True)
            with open(_pid_file(), "w", encoding="utf-8") as fh:
                fh.write(str(_state["sshd"].pid))
        except OSError as exc:
            raise ActionError(f"proot could not start: {exc}") from None
        finally:
            log.close()
        config.update_config(linux_autostart=True)
        deadline = time.time() + START_WAIT
        while time.time() < deadline:
            if _state["sshd"].poll() is not None:
                return False, "The SSH server stopped right away: " + _log_tail()
            if port_open("127.0.0.1", port()):
                return True, f"Linux started (SSH on port {port()})."
            time.sleep(0.5)
    return False, "The SSH server did not answer yet: " + _log_tail()


def _log_tail():
    try:
        with open(os.path.join(base(), "sshd.log"), "rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - 300))
            return fh.read().decode("utf-8", "replace").strip().splitlines()[-1]
    except (OSError, IndexError):
        return "no log"


def _sshd_groups():
    """Every proot running sshd from our folder, including one an older version of the app left behind."""
    found = []
    for name in os.listdir("/proc") if os.path.isdir("/proc") else []:
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/cmdline", "rb") as fh:
                argv = fh.read().split(b"\0")
        except OSError:
            continue
        if _is_our_proot(argv[0]) and b"/usr/sbin/sshd" in argv:
            found.append(int(name))
    return found


def _stop_locked():
    proc = _state["sshd"]
    _state["sshd"] = None
    pids = set(_sshd_groups()) | ({proc.pid} if proc and proc.poll() is None else set())
    for pid in pids:
        _end_group(pid, proc if proc and proc.pid == pid else None)
    try:
        os.remove(_pid_file())
    except OSError:
        pass


def _end_group(pid, proc):
    """proot leads its own process group: signalling the group ends sshd too. Old kernels have no
    PTRACE_O_EXITKILL, so killing proot alone would leave sshd running untraced."""
    if pid:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(pid, sig)          # proot leads its own session: this ends sshd too
            except OSError:
                break
            deadline = time.time() + 5
            while time.time() < deadline and os.path.exists(f"/proc/{pid}"):
                if proc and proc.poll() is not None:
                    break
                time.sleep(0.2)
            if not os.path.exists(f"/proc/{pid}") or (proc and proc.poll() is not None):
                break


def stop(remember=True):
    with _lock:
        _stop_locked()
    if remember:
        config.update_config(linux_autostart=False)
    return True, "Linux stopped (SSH is off)."


def autostart():
    """At boot: start SSH again when it was running before."""
    if installed() and has_sshd() and config.load_config().get("linux_autostart"):
        threading.Thread(target=start, name="linux-start", daemon=True).start()


def _make_writable(func, path, _exc):
    """rmtree's retry: packages leave read-only folders behind, which the app owns and may open up."""
    parent = os.path.dirname(path)
    os.chmod(parent, os.stat(parent).st_mode | stat.S_IRWXU)
    if os.path.isdir(path) and not os.path.islink(path):
        os.chmod(path, os.stat(path).st_mode | stat.S_IRWXU)
    func(path)


def uninstall(progress=lambda text: None):
    progress("Stopping Linux")
    stop()
    progress("Removing Linux")
    folder = base()
    for name in os.listdir(folder):
        path = os.path.join(folder, name)
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path, onexc=_make_writable)
        else:
            os.remove(path)
    config.update_config(linux_autostart=False)
    return "Linux removed."
