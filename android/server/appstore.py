"""The store as the server uses it: what is installed, and the one background install job."""

import os
import re
import shutil
import sys
import tempfile
import time
import urllib.parse

import bridge
import jarvis
import pclink
import root
import store
from common import ActionError, ValidationError
from config import load_config

STORE_JOB = store.Job()
HIDDEN_KINDS = {"rootfs"}   # data the Linux installer uses, not something to pick in the store
PACKAGE_CACHE_SECONDS = 20
PACKAGE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z0-9_]+)+$")
_package_cache = {"time": 0.0, "names": set()}


def installed_packages():
    if time.time() - _package_cache["time"] > PACKAGE_CACHE_SECONDS:
        ok, text = bridge.send("packages", timeout=60)
        _package_cache.update(time=time.time(), names=set(text.split()) if ok else set())
    return _package_cache["names"]


def forget_packages():
    _package_cache["time"] = 0.0


def site_packages():
    return os.path.join(sys.prefix, "lib", f"python{sys.version_info[0]}.{sys.version_info[1]}", "site-packages")


def runtime_extra_installed(item):
    """A runtime extra counts as installed when its module's folder is in the runtime's site-packages."""
    return os.path.isdir(os.path.join(site_packages(), item.get("module", item["id"])))


def _installed_marker(item, packages):
    kind = item["kind"]
    if kind == "hermes":
        return store.hermes_version()
    if kind == "apk":
        return (item.get("version") or "yes") if item["package"] in packages else None
    return item["version"] if item["id"] == "python" or runtime_extra_installed(item) else None


LISTED_KEYS = ("id", "name", "category", "description", "version", "kind", "default", "icon", "source",
               "notes", "package", "license", "min_sdk")
CATEGORY_ICONS = {"AI": "👾", "Media": "🎬", "Internet": "🌐", "Tools": "🔧", "Games": "🎮", "System": "🔧"}


def _entry(item, packages):
    size = sum(f.get("size", 0) for f in item.get("files", []))
    entry = {key: item.get(key) for key in LISTED_KEYS}
    entry["icon"] = entry["icon"] or CATEGORY_ICONS.get(item.get("category"), "📦")
    entry["source"] = entry["source"] or "project"
    entry.update(size=size, installed=_installed_marker(item, packages), fixed=item["id"] == "python",
                 verified=all("sha256" in f for f in item.get("files", [])),
                 on_tablet=bool(item["kind"] == "apk" and store.local_apk(item)))
    return entry


def store_listing():
    try:
        packages = installed_packages()
    except OSError:
        packages = set()
    items = [_entry(item, packages) for item in store.load_catalog().get("items", []) if item["kind"] not in HIDDEN_KINDS]
    paired = bool(load_config().get("token"))
    return {"items": items, "job": STORE_JOB.snapshot(), "root": root.available(),
            "pc": {"paired": paired, "online": paired and pclink.PC.online()}}


# --------------------------------------------------------------------------------------
# F-Droid search, through the paired PC (the index is far too big for the tablet)
# --------------------------------------------------------------------------------------
SEARCH_RESULTS = {}        # id -> the PC's answer for an F-Droid app, so it can be installed afterwards
SEARCH_KEEP = 300


def search(query):
    query = " ".join(str(query or "").split())[:80]
    if len(query) < 2:
        raise ValidationError("type at least two letters")
    if not load_config().get("token"):
        raise ActionError("Searching F-Droid goes through the PC app: pair the tablet with the PC first.")
    sdk = store.device_sdk()
    reply = pclink.PC.request("GET", "/api/store/search?" + urllib.parse.urlencode({"q": query, "sdk": sdk}))
    if not reply.get("online") or reply.get("error"):
        raise ActionError("Searching F-Droid needs the PC app: " + (reply.get("error") or "the PC is offline"))
    try:
        packages = installed_packages()
    except OSError:
        packages = set()
    found = []
    for raw in (reply.get("data") or {}).get("items", [])[:60]:
        if not (isinstance(raw, dict) and str(raw.get("id", "")).startswith("fdroid:") and len(str(raw.get("sha256", ""))) == 64):
            continue
        item = {"id": raw["id"][:140], "name": str(raw.get("name", ""))[:80], "category": str(raw.get("category", "Tools"))[:20],
                "kind": "apk", "source": "fdroid", "package": str(raw.get("package", ""))[:140],
                "version": str(raw.get("version", ""))[:40], "description": str(raw.get("description", ""))[:200],
                "license": str(raw.get("license", ""))[:40], "min_sdk": raw.get("min_sdk"),
                "files": [{"path": os.path.basename(str(raw.get("url", "app.apk"))), "url": str(raw.get("url", "")),
                           "sha256": raw["sha256"], "size": int(raw.get("size") or 0)}]}
        if not (item["files"][0]["url"].startswith("https://f-droid.org/") and PACKAGE_RE.match(item["package"])):
            continue
        SEARCH_RESULTS[item["id"]] = item
        found.append(_entry(item, packages))
    while len(SEARCH_RESULTS) > SEARCH_KEEP:
        SEARCH_RESULTS.pop(next(iter(SEARCH_RESULTS)))
    return {"items": found, "query": query}


def find(item_id):
    if item_id in SEARCH_RESULTS:
        return SEARCH_RESULTS[item_id]
    try:
        return store.find_item(item_id)
    except KeyError:
        raise ValidationError("unknown store item (search again)")


# --------------------------------------------------------------------------------------
# Open and remove installed apps
# --------------------------------------------------------------------------------------
def open_app(package):
    if not PACKAGE_RE.match(str(package or "")):
        raise ValidationError("not a package name")
    ok, text = bridge.send("launch", package, timeout=15)
    if not ok:
        raise ActionError(text or "could not open the app")
    return "Opened."


def uninstall_app(package):
    if not PACKAGE_RE.match(str(package or "")):
        raise ValidationError("not a package name")
    if root.available():
        ok, text = root.run(["pm", "uninstall", package], 120)
        forget_packages()
        if not ok or "Success" not in text:
            raise ActionError(text[-200:] or "pm uninstall failed")
        return "Removed."
    ok, text = bridge.send("uninstall", package, timeout=15)
    forget_packages()
    if not ok:
        raise ActionError(text or "could not remove the app")
    return text or "Confirm the removal on the tablet screen."


def _fetch_item_file(item, entry, folder, progress):
    """The entry's file: the copy the PC dropped (if it matches the catalog), else the entry's URL, else the repository."""
    name = os.path.basename(entry["path"])
    dropped = os.path.join(store.DROP_DIR, name)
    if os.path.isfile(dropped) and store.sha256_of(dropped) == entry["sha256"]:
        return dropped
    path = os.path.join(folder, name)
    progress("Downloading")
    url = entry.get("url") or store.REPO_RAW.format(ref=store.load_catalog().get("ref", "main")) + entry["path"]
    store.fetch(url, path, entry["sha256"])
    return path


def _install_runtime_extra(item, progress):
    """A runtime bundle (numpy) unpacked over the app's Python."""
    with tempfile.TemporaryDirectory() as tmp:
        path = _fetch_item_file(item, item["files"][0], tmp, progress)
        progress("Unpacking")
        store._safe_extract(path, os.path.dirname(sys.prefix.rstrip("/")))   # the runtime root, above usr/
    return f"{item['name']} installed. Turn the microphone on to use it."


def _install_wheel(item, progress):
    """A pure-Python wheel (yt-dlp) extracted into the runtime's site-packages; pip is not needed."""
    with tempfile.TemporaryDirectory() as tmp:
        path = _fetch_item_file(item, item["files"][0], tmp, progress)
        progress("Installing")
        store.extract_wheel(path, site_packages())
    return f"{item['name']} {item['version']} installed."


def _install_hermes(progress):
    result = store.install_hermes(progress=progress)
    jarvis.configure_hermes()
    return f"Hermes {result['version']} installed."


def start_job(name, work):
    """Runs work(progress) in the background; one job at a time."""
    try:
        STORE_JOB.start(name, work)
    except RuntimeError as exc:
        raise ActionError(str(exc))


def start_store_install(item_id):
    item = find(item_id)

    def work(progress):
        if item["kind"] == "hermes":
            return _install_hermes(progress)
        if item["kind"] == "apk":
            paired = bool(load_config().get("token"))
            message = store.install_apk(item, progress, pclink.PC if paired else None)
            forget_packages()
            return message
        if item["kind"] == "runtime" and item["id"] != "python":
            return _install_runtime_extra(item, progress)
        if item["kind"] == "wheel":
            return _install_wheel(item, progress)
        raise ActionError("This cannot be installed from here.")

    start_job(item_id, work)


def install_hermes_from_bundle(bundle):
    def from_bundle(progress):
        result = store.install_hermes(bundle, progress=progress)
        shutil.rmtree(bundle, ignore_errors=True)
        jarvis.configure_hermes()
        return f"Hermes {result['version']} installed."
    STORE_JOB.start("hermes", from_bundle)
