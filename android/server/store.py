#!/usr/bin/env python3
"""
The package store: what can be installed on the tablet, and the Hermes installer.

The catalog (android/store/catalog.json) lists APKs and bundles with versions and checksums. Each
app has a source: "fdroid" or "web" (open source, from F-Droid or its makers).
Nothing is fetched until someone installs an app; then the file comes from the closest place that
has it: a copy on the tablet, the paired PC, or the internet (F-Droid, or the makers' release page).
Every file is checked against the catalog's SHA-256 before use. Nothing comes from APK mirrors.

Standard library only. Runs inside the tablet app's Python runtime.
"""

import compileall
import hashlib
import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile

import bridge
import root

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_RAW = "https://raw.githubusercontent.com/ahmetxdxd/my-old-tablet-server/{ref}/"
DROP_DIR = os.environ.get("TABLET_DROP_DIR", "/sdcard/MyTabletServer")
HERMES_ROOT = os.environ.get("TABLET_HERMES_ROOT", "/opt/hermes-agent")
BIN_DIR = os.environ.get("TABLET_BIN_DIR", "/usr/local/bin")
CHUNK = 256 * 1024


# --------------------------------------------------------------------------------------
# Catalog
# --------------------------------------------------------------------------------------
def catalog_path():
    for path in (os.path.join(HERE, "catalog.json"),
                 os.path.join(HERE, "..", "store", "catalog.json")):
        if os.path.exists(path):
            return path
    return None


def load_catalog():
    path = catalog_path()
    if not path:
        return {"version": 0, "ref": "main", "items": []}
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def find_item(item_id):
    for item in load_catalog()["items"]:
        if item["id"] == item_id:
            return item
    raise KeyError(item_id)


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


class DownloadError(ValueError):
    """The file could not be fetched (no internet, server error): not a checksum problem."""


def fetch(url, dest, expected_sha=None, progress=None):
    """Downloads to dest atomically, refusing anything that does not match the catalog."""
    tmp = dest + ".part"
    req = urllib.request.Request(url, headers={"User-Agent": "my-tablet-server"})
    try:
        resp = urllib.request.urlopen(req, timeout=60)
    except urllib.error.HTTPError as exc:
        raise DownloadError(f"the download server answered {exc.code} for {os.path.basename(dest)}") from None
    except (urllib.error.URLError, TimeoutError) as exc:
        reason = getattr(exc, "reason", exc)
        detail = "" if isinstance(reason, OSError) and getattr(reason, "errno", 0) in (-2, -3, -5) else f" ({reason})"
        raise DownloadError(f"the tablet is not online{detail}") from None
    with resp, open(tmp, "wb") as out:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        for chunk in iter(lambda: resp.read(CHUNK), b""):
            out.write(chunk)
            done += len(chunk)
            if progress and total:
                progress(done, total)
    if expected_sha and sha256_of(tmp) != expected_sha:
        os.remove(tmp)
        raise ValueError(f"checksum mismatch for {os.path.basename(dest)}")
    os.replace(tmp, dest)


# --------------------------------------------------------------------------------------
# Android apps
# --------------------------------------------------------------------------------------
PC_FILE_PATH = "/api/store/file/{id}?sdk={sdk}"


def device_sdk():
    try:
        return int(subprocess.run(["getprop", "ro.build.version.sdk"], capture_output=True, text=True,
                                  timeout=5).stdout.strip() or 19)
    except (OSError, ValueError, subprocess.SubprocessError):
        return 19


def apk_url(item):
    """Where the tablet may download the APK itself: F-Droid or the makers' own release page."""
    return item["files"][0].get("url")


def local_apk(item):
    """An APK already on the tablet (dropped by the PC), if it matches the catalog."""
    entry = item["files"][0]
    name = os.path.basename(entry["path"])
    for folder in (DROP_DIR, os.path.join(DROP_DIR, "apps"), os.path.join(DROP_DIR, "downloads")):
        path = os.path.join(folder, name)
        if os.path.isfile(path) and (not entry.get("sha256") or sha256_of(path) == entry["sha256"]):
            return path
    return None


def how_to_get(item):
    """What the owner can do when no source worked."""
    return ("Connect the tablet to Wi-Fi, or pair it with the PC (the PC sends the app), or attach it over USB "
            f"and run on the PC: tablet store install {item['id']}")


def download_apk(item, progress, pc=None):
    """The APK's path, from the closest source that has it: a copy on the tablet, the paired PC, the internet.
    Every file is checked against the catalog's SHA-256 before it is used."""
    found = local_apk(item)
    if found:
        return found
    entry = item["files"][0]
    if not entry.get("sha256"):
        raise ValueError(f"{item['name']} has no checksum in the catalog; install it from the PC instead.")
    folder = os.path.join(DROP_DIR, "downloads")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, os.path.basename(entry["path"]))
    failures = []
    if pc is not None:
        try:
            progress("Getting it from the PC")
            return pc.download(PC_FILE_PATH.format(id=item["id"], sdk=device_sdk()), path, entry["sha256"],
                               lambda done, total: progress(f"From the PC {done * 100 // total}%"))
        except (OSError, ValueError) as exc:
            failures.append(f"PC: {exc}")
    url = apk_url(item)
    if url:
        try:
            fetch(url, path, entry["sha256"], lambda done, total: progress(f"Downloading {done * 100 // total}%"))
            return path
        except (DownloadError, ValueError) as exc:
            failures.append(f"internet: {exc}")
    raise DownloadError(f"{item['name']} could not be fetched ({'; '.join(failures) or 'no source'}). {how_to_get(item)}")


def install_apk(item, progress=lambda text: None, pc=None):
    """Installs a catalog APK: silently with root (`pm install -r`), otherwise Android asks the owner to confirm."""
    path = download_apk(item, progress, pc)
    progress("Installing")
    if root.available():
        ok, text = root.run(["pm", "install", "-r", path], 300)
        if not ok or "Success" not in text:
            raise ValueError(text[-200:] or "pm install failed")
        return f"{item['name']} installed."
    ok, text = bridge.send("install", path, timeout=60)
    if not ok:
        raise ValueError(text)
    return text or f"{item['name']}: confirm the installation on the tablet screen."


# --------------------------------------------------------------------------------------
# Hermes Agent
# --------------------------------------------------------------------------------------
def extract_wheel(path, target):
    """A wheel is a zip laid out for site-packages. This avoids pip, which needs a real /lib/ld-musl."""
    with zipfile.ZipFile(path) as archive:
        for name in archive.namelist():
            parts = name.split("/")
            if parts[0].endswith(".data"):
                if len(parts) < 3 or parts[1] not in ("purelib", "platlib"):
                    continue  # scripts and headers are not needed
                parts = parts[2:]
            if ".." in parts:
                raise ValueError(f"unsafe path in {os.path.basename(path)}: {name}")
            dest = os.path.join(target, *parts)
            if name.endswith("/"):
                os.makedirs(dest, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with archive.open(name) as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out)


def _safe_extract(tar_path, target):
    os.makedirs(target, exist_ok=True)
    with tarfile.open(tar_path) as archive:
        archive.extractall(target, filter="data")


def hermes_version(root=None):
    try:
        with open(os.path.join(root or HERMES_ROOT, "VERSION"), encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return None


def hermes_env(root=None):
    """Environment that runs the installed Hermes, in the chroot and in rootless mode alike."""
    root = root or HERMES_ROOT
    env = dict(os.environ)
    paths = [os.path.join(root, "deps"), os.path.join(root, "src")]
    if env.get("PYTHONPATH"):
        paths.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = ":".join(paths)
    env.setdefault("HOME", os.path.expanduser("~"))
    certs = os.path.join(root, "deps", "certifi", "cacert.pem")
    if os.path.exists(certs):
        env["SSL_CERT_FILE"] = certs
    return env


def hermes_argv(*args):
    return [sys.executable, "-m", "hermes_cli.main", *args]


def write_launcher(root=None):
    """A `hermes` command, so the terminal and scripts can use it too."""
    root = root or HERMES_ROOT
    shell = "/system/bin/sh" if not os.path.exists("/bin/sh") else "/bin/sh"
    deps, src = os.path.join(root, "deps"), os.path.join(root, "src")
    certs = os.path.join(deps, "certifi", "cacert.pem")
    extra = os.environ.get("PYTHONPATH", "")
    extra = ":" + extra if extra else ""
    body = (f"#!{shell}\n"
            f"export PYTHONPATH={shlex.quote(deps + ':' + src + extra)}\n"
            f"export SSL_CERT_FILE={shlex.quote(certs)}\n"
            f'exec {shlex.quote(sys.executable)} -m hermes_cli.main "$@"\n')
    os.makedirs(BIN_DIR, exist_ok=True)
    path = os.path.join(BIN_DIR, "hermes")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(body)
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def find_hermes_bundle():
    """A folder holding hermes-agent-*.tar.gz and wheels/, if one has been dropped on this device."""
    candidates = [os.path.join(DROP_DIR, "hermes"), "/opt/store/hermes",
                  os.path.join(HERE, "..", "store", "hermes")]
    for folder in candidates:
        if os.path.isdir(folder) and any(n.startswith("hermes-agent-") for n in os.listdir(folder)):
            return folder
    return None


def download_hermes(item, folder, progress):
    """Fetches the bundle from the project's repository, for installs without a PC."""
    base = REPO_RAW.format(ref=load_catalog().get("ref", "main"))
    files = item["files"]
    for index, entry in enumerate(files):
        dest = os.path.join(folder, entry["path"].split("store/hermes/", 1)[1])
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        progress(f"Downloading {index + 1} of {len(files)}")
        fetch(base + entry["path"], dest, entry["sha256"])
    return folder


def install_hermes(bundle=None, root=None, progress=lambda text: None):
    """Installs Hermes from a bundle folder (or downloads one). Existing settings are untouched:
    they live in ~/.hermes, and only the program under `root` is replaced."""
    root = root or HERMES_ROOT
    item = find_item("hermes") if catalog_path() else None
    bundle = bundle or find_hermes_bundle()
    temp = None
    try:
        if not bundle:
            if not item:
                raise ValueError("no Hermes bundle here and no catalog to download one from")
            temp = tempfile.mkdtemp(prefix="hermes-")
            bundle = download_hermes(item, temp, progress)
        sources = [n for n in os.listdir(bundle) if n.startswith("hermes-agent-") and n.endswith(".tar.gz")]
        if not sources:
            raise ValueError(f"no Hermes source archive in {bundle}")
        version = sources[0][len("hermes-agent-"):-len(".tar.gz")]

        staging = root + ".new"
        shutil.rmtree(staging, ignore_errors=True)
        progress("Unpacking Hermes")
        _safe_extract(os.path.join(bundle, sources[0]), os.path.join(staging, "src"))
        wheels_dir = os.path.join(bundle, "wheels")
        wheels = sorted(n for n in os.listdir(wheels_dir) if n.endswith(".whl") and not n.startswith("pip-"))
        for index, name in enumerate(wheels):
            progress(f"Installing libraries {index + 1} of {len(wheels)}")
            extract_wheel(os.path.join(wheels_dir, name), os.path.join(staging, "deps"))
        # Hermes is thousands of modules: compiling now saves a minute on every first use
        progress("Preparing for first use (a few minutes)")
        for folder in ("src", "deps"):
            compileall.compile_dir(os.path.join(staging, folder), quiet=2, legacy=False, stripdir=staging, prependdir=root)
        with open(os.path.join(staging, "VERSION"), "w", encoding="utf-8") as fh:
            fh.write(version + "\n")

        # Swap only once everything unpacked, so a failure leaves the old install working
        old = root + ".old"
        shutil.rmtree(old, ignore_errors=True)
        if os.path.exists(root):
            os.rename(root, old)
        os.rename(staging, root)
        shutil.rmtree(old, ignore_errors=True)
        launcher = write_launcher(root)
        return {"version": version, "root": root, "launcher": launcher}
    finally:
        if temp:
            shutil.rmtree(temp, ignore_errors=True)


class Job:
    """One background install at a time, with text the panel can show."""

    def __init__(self):
        self.lock = threading.Lock()
        self.item = None
        self.message = ""
        self.ok = None

    def start(self, item_id, work):
        with self.lock:
            if self.item:
                raise RuntimeError(f"{self.item} is still installing")
            self.item, self.message, self.ok = item_id, "Starting", None

        def run():
            try:
                result = work(self.set_message)
                self.message, self.ok = result or "Installed.", True
            except Exception as exc:  # shown to the user; nothing else is waiting on this thread
                self.message, self.ok = f"Failed: {exc}", False
            finally:
                self.last_item, self.item = self.item, None

        threading.Thread(target=run, daemon=True).start()

    last_item = None

    def set_message(self, text):
        self.message = text

    def snapshot(self):
        return {"item": self.item or self.last_item, "running": bool(self.item), "message": self.message, "ok": self.ok,
                "time": time.time()}


def main(argv):
    if len(argv) >= 2 and argv[1] == "install-hermes":
        bundle = argv[2] if len(argv) > 2 else None
        result = install_hermes(bundle, progress=lambda text: print(text, flush=True))
        print(f"Hermes {result['version']} installed in {result['root']} (command: {result['launcher']})")
        return 0
    if len(argv) >= 2 and argv[1] == "list":
        for item in load_catalog()["items"]:
            print(f"{item['id']:14} {item.get('version', ''):12} {item['name']}")
        return 0
    print("usage: store.py list | install-hermes [bundle-folder]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
