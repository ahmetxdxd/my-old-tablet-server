"""The package store on the PC: catalog (SHA-256 checked) -> install on the tablet.

The project carries no third-party apps. Each has a source: "fdroid" (from F-Droid) or "web" (from its
makers' own release page), all open source, downloaded when someone installs one. Every file must match
the SHA-256 pinned in the catalog or given by F-Droid's index. `fdroid:<package>` installs any F-Droid app that runs on the tablet (see search). APKs go through `adb install`; over Wi-Fi the tablet fetches
them from the PC agent (/api/store/file/<id>). `sync_apps` leaves copies on the tablet only when
asked to (tablet store sync); the Hermes bundle and
the numpy runtime are pushed into the drop folder and installed by the tablet server
(remote action `store_install`); yt-dlp is a wheel the tablet downloads itself. Python itself is part of `tablet install` / `tablet update`.
"""

import hashlib
import json
import os
import urllib.request

from . import config, fdroid, paths
from .adb import AdbError

CHUNK = 256 * 1024
DROP = "/sdcard/MyTabletServer"


class StoreError(Exception):
    pass


def catalog_path():
    return paths.repo_path("android", "store", "catalog.json")


def load_catalog():
    try:
        with open(catalog_path(), encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {"version": 0, "ref": "main", "items": []}


def find_item(item_id):
    for item in load_catalog()["items"]:
        if item["id"] == item_id:
            return item
    raise StoreError(f"No store item called '{item_id}'. See: tablet store")


def sha256_of(file_path):
    digest = hashlib.sha256()
    with open(file_path, "rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def package_file(entry):
    return paths.repo_path(entry["path"])


def fetch(url, dest, expected_sha):
    """Download atomically; anything that does not match the catalog checksum is thrown away."""
    if not url.startswith("https://"):
        raise StoreError("Refusing a download that is not https.")
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = dest + ".part"
    request = urllib.request.Request(url, headers={"User-Agent": "my-tablet-server"})
    with urllib.request.urlopen(request, timeout=60) as response, open(tmp, "wb") as out:
        for chunk in iter(lambda: response.read(CHUNK), b""):
            out.write(chunk)
    if sha256_of(tmp) != expected_sha:
        os.remove(tmp)
        raise StoreError(f"Checksum mismatch for {os.path.basename(dest)}; the file was discarded.")
    os.replace(tmp, dest)


def listing(installed_packages=None, tablet_installed=None):
    """Catalog items with local availability and whether the tablet has them.

    tablet_installed: {id: installed} from the tablet's own store (covers Hermes, numpy, yt-dlp);
    without it only APKs can be checked, from the package list.
    """
    items = []
    for item in load_catalog()["items"]:
        if item["kind"] == "rootfs":      # used by the Linux installer, not an app to pick
            continue
        files = item.get("files", [])
        source = item.get("source") or "project"
        items.append({
            "id": item["id"], "name": item["name"], "category": item["category"], "kind": item["kind"],
            "icon": item.get("icon", ""), "source": source, "notes": item.get("notes", ""),
            "package": item.get("package", ""), "license": item.get("license", ""),
            "version": item.get("version", ""), "description": item.get("description", ""),
            "default": bool(item.get("default")), "size": sum(f.get("size", 0) for f in files),
            "verified": all(f.get("sha256") for f in files),
            "installed": _installed(item, installed_packages, tablet_installed)})
    return items


def _installed(item, installed_packages, tablet_installed):
    if tablet_installed and item["id"] in tablet_installed:
        return bool(tablet_installed[item["id"]])
    if item["kind"] == "apk" and installed_packages is not None:
        return item.get("package") in installed_packages
    return None


def device_profile(adb=None, serial=None):
    """(sdk, abis) of the tablet, for picking F-Droid versions. Android 4.4 on ARMv7 when unknown."""
    if adb is None or not serial:
        return fdroid.DEFAULT_SDK, fdroid.DEFAULT_ABIS
    try:
        out = adb.shell(serial, "getprop ro.build.version.sdk; getprop ro.product.cpu.abi; getprop ro.product.cpu.abi2",
                        timeout=10).out.split()
        sdk = int(out[0])
        abis = tuple(a for a in out[1:] if a) or fdroid.DEFAULT_ABIS
        return sdk, abis
    except (AdbError, ValueError, IndexError, OSError):
        return fdroid.DEFAULT_SDK, fdroid.DEFAULT_ABIS


def search(query, sdk=fdroid.DEFAULT_SDK, abis=fdroid.DEFAULT_ABIS, say=lambda text: None, limit=40):
    """F-Droid apps that run on the tablet and match `query`; ids are fdroid:<package>."""
    try:
        return fdroid.search(query, fdroid.load(say), sdk, abis, limit)
    except fdroid.FdroidError as exc:
        raise StoreError(str(exc))


def find_any(item_id, sdk=fdroid.DEFAULT_SDK, abis=fdroid.DEFAULT_ABIS, say=lambda text: None):
    """A catalog item, or an F-Droid app (fdroid:<package>) turned into one."""
    if not str(item_id).startswith(fdroid.PREFIX):
        return find_item(item_id)
    try:
        found = fdroid.resolve(item_id, fdroid.load(say), sdk, abis)
    except fdroid.FdroidError as exc:
        raise StoreError(str(exc))
    return {"id": found["id"], "name": found["name"], "category": found["category"], "kind": "apk",
            "source": "fdroid", "package": found["package"], "version": found["version"],
            "files": [{"path": os.path.basename(found["url"]), "url": found["url"], "sha256": found["sha256"],
                       "size": found["size"]}]}


def ensure_local_apk(item, say=lambda text: None):
    """Path of the APK in this PC's cache, downloaded and checked against its SHA-256 when missing."""
    entry = item["files"][0]
    try:
        return fdroid.fetch_apk(entry.get("url", ""), entry.get("sha256"), say)
    except fdroid.FdroidError as exc:
        raise StoreError(str(exc))


APPS_DIR = DROP + "/apps"


def apps_to_copy(root=None):
    """[(catalog item, file name, size)] of the helper apps, which the tablet can keep copies of: its own
    store looks in the drop folder first, so these install from its panel without internet.
    """
    catalog = os.path.join(root, "android", "store", "catalog.json") if root else catalog_path()
    try:
        with open(catalog, encoding="utf-8") as handle:
            items = json.load(handle).get("items", [])
    except (OSError, ValueError):
        return []
    return [(item, os.path.basename(item["files"][0]["path"]), item["files"][0]["size"])
            for item in items if item.get("kind") == "apk" and item.get("helper")]


def sync_apps(adb, serial, root=None, say=print):
    """Copy the store's APKs to the tablet (APPS_DIR), skipping the ones already there. Returns how many were copied."""
    wanted = apps_to_copy(root)
    if not wanted:
        return 0
    adb.shell(serial, f"mkdir -p {APPS_DIR}", timeout=15)
    listing = adb.shell(serial, f"ls -l {APPS_DIR} 2>/dev/null", timeout=20).out
    have = {}
    for line in listing.splitlines():
        parts = line.split()
        if parts:
            have[parts[-1]] = parts      # toolbox and toybox print the size in different columns
    missing = [entry for entry in wanted if str(entry[2]) not in have.get(entry[1], ())]
    if missing:
        say(f"Copying {len(missing)} store apps to the tablet ({sum(m[2] for m in missing) // 1048576} MB)...")
    copied = 0
    for item, name, _size in missing:
        try:
            path = ensure_local_apk(item, say)
        except StoreError as exc:         # offline: the others may still be copied
            say(f"{item['name']} was skipped: {exc}")
            continue
        adb.push(serial, path, f"{APPS_DIR}/{name}")
        forget_download(path)
        copied += 1
    return copied


def forget_download(path):
    """Delete a downloaded APK from the PC's cache once the tablet has it."""
    try:
        os.remove(path)
    except OSError:
        pass


def install_apk(adb, serial, item_id, say=print):
    sdk, abis = device_profile(adb, serial)
    item = find_any(item_id, sdk, abis, say)
    if item["kind"] != "apk":
        raise StoreError(f"{item['name']} is not an APK.")
    path = ensure_local_apk(item, say)
    say(f"Installing {item['name']}...")
    ok, detail = adb.install(serial, path)
    if not ok:
        raise StoreError(f"Could not install {item['name']}: {detail}")
    forget_download(path)
    return f"{item['name']} installed"


def install_bundle(adb, serial, item, lk, say=print):
    """hermes / numpy / yt-dlp: copy the files (when we have them) into the drop folder, let the tablet install them."""
    if item["kind"] == "rootfs":
        raise StoreError("The Linux root filesystem is installed by: tablet install  (rooted tablets)")
    if item["kind"] == "runtime" and item["id"] == "python":
        raise StoreError("The Python runtime is installed by: tablet install  (or tablet update)")
    folders = {"hermes": ("hermes", os.path.dirname(package_file(item["files"][0])))}
    if item["id"] in folders:
        remote_name, local_dir = folders[item["id"]]
        say(f"Copying {item['name']} to the tablet...")
        adb.shell(serial, f"rm -r {DROP}/{remote_name}; mkdir -p {DROP}/{remote_name}")
        adb.push(serial, local_dir + "/.", f"{DROP}/{remote_name}/")
    else:
        # Files that are not in this checkout (the yt-dlp wheel) are fetched here, so a tablet without
        # internet gets them too; the tablet checks them against the catalog again.
        for entry in item["files"]:
            local = package_file(entry)
            if not os.path.exists(local):
                if not (entry.get("url") and entry.get("sha256")):
                    continue
                local = os.path.join(config.config_dir(), "cache", os.path.basename(entry["path"]))
                if not (os.path.exists(local) and sha256_of(local) == entry["sha256"]):
                    say(f"Downloading {os.path.basename(entry['path'])}...")
                    try:
                        fetch(entry["url"], local, entry["sha256"])
                    except OSError:       # the tablet tries the download itself
                        continue
            say(f"Copying {os.path.basename(entry['path'])}...")
            adb.push(serial, local, f"{DROP}/{os.path.basename(entry['path'])}")
    lk.action_or_raise("store_install", id=item["id"])
    return lk.wait_job(progress=say)


def install(item_id, adb, serial, lk, say=print):
    item = find_item(item_id) if not str(item_id).startswith(fdroid.PREFIX) else {"kind": "apk"}
    try:
        if item["kind"] == "apk":
            return install_apk(adb, serial, item_id, say)
        return install_bundle(adb, serial, item, lk, say)
    except AdbError as exc:
        raise StoreError(str(exc))


def format_listing(items, device):
    lines = [f"Tablet: {device or 'not connected'}", ""]
    last = None
    for item in items:
        if item["category"] != last:
            lines.append(f"[{item['category']}]")
            last = item["category"]
        mark = "x" if item["installed"] else " "
        size = f"{item['size'] / 1048576:.1f} MB" if item["size"] else ""
        where = {"fdroid": "F-Droid", "web": "Official"}.get(item.get("source"), "")
        lines.append(f" [{mark}] {item['id']:13} {item['name']:26} {size:>8}  {where:11} {item['description']}")
    lines += ["", "Install with: tablet store install <id>      More apps: tablet store search <words>"]
    return "\n".join(lines)


def format_search(results):
    if not results:
        return "No F-Droid app that runs on this tablet matches."
    lines = []
    for r in results:
        lines.append(f" {r['id']:45} {r['name'][:28]:28} {r['version'][:12]:12} {r['size'] / 1048576:6.1f} MB"
                     f"  {r['description'][:60]}")
    lines += ["", "Install with: tablet store install fdroid:<package>"]
    return "\n".join(lines)


def install_and_launch(adb, serial, item_id, say=print):
    """Games and other APK items: install when missing, then start them (adb `monkey`)."""
    item = find_any(item_id)
    if item["kind"] != "apk" or not item.get("package"):
        raise StoreError(f"{item['name']} cannot be started like an app.")
    if item["package"] not in adb.packages(serial):
        install_apk(adb, serial, item_id, say)
    adb.shell(serial, f"monkey -p {item['package']} -c android.intent.category.LAUNCHER 1")
    return f"{item['name']} started on the tablet."
