"""F-Droid as the store's source of internet apps: search, pick a version the tablet can run, download it.

F-Droid builds every app from its published source and signs the result. Its index lists each APK
with a SHA-256; nothing is installed unless the downloaded file matches it. The main repository keeps
the newest versions and the archive keeps older ones, which is where most versions for Android 4.x are.

The two indexes (about 27 MB together) are downloaded at most once a day and boiled down to a small
file in the config folder: per app its name, summary, licence and the versions old tablets can use.
"""

import hashlib
import json
import os
import re
import time
import urllib.request
import zipfile

from . import config

REPOS = (("repo", "https://f-droid.org/repo/"), ("archive", "https://f-droid.org/archive/"))
CACHE_SECONDS = 24 * 3600
MAX_MIN_SDK = 34                       # newer Android is dropped; 24+ keeps Termux & co. for newer tablets
DEFAULT_SDK = 19                       # Android 4.4
DEFAULT_ABIS = ("armeabi-v7a", "armeabi")
CHUNK = 256 * 1024
PREFIX = "fdroid:"
CATEGORY_MAP = (
    ("Games", "Games"), ("Multimedia", "Media"), ("Internet", "Internet"), ("Connectivity", "Internet"),
    ("Phone & SMS", "Internet"), ("Navigation", "Tools"), ("Reading", "Tools"), ("Science & Education", "Tools"),
)


class FdroidError(Exception):
    pass


def cache_dir():
    return os.path.join(config.config_dir(), "cache", "fdroid")


def compact_path():
    return os.path.join(cache_dir(), "compact.json")


def _download(url, dest, expected_sha=None):
    if not url.startswith("https://"):
        raise FdroidError("Refusing a download that is not https.")
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = dest + ".part"
    request = urllib.request.Request(url, headers={"User-Agent": "my-tablet-server"})
    digest = hashlib.sha256()
    try:
        with urllib.request.urlopen(request, timeout=120) as response, open(tmp, "wb") as out:
            for chunk in iter(lambda: response.read(CHUNK), b""):
                out.write(chunk)
                digest.update(chunk)
    except OSError as exc:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise FdroidError(f"Could not download {os.path.basename(dest)}: {getattr(exc, 'reason', exc)}") from None
    if expected_sha and digest.hexdigest() != expected_sha:
        os.remove(tmp)
        raise FdroidError(f"{os.path.basename(dest)} does not match its checksum; the file was discarded.")
    os.replace(tmp, dest)
    return dest


def _text(app, key):
    """An app's name or summary: top level in older entries, under localized/en-US in newer ones."""
    if app.get(key):
        return app[key]
    localized = app.get("localized") or {}
    for lang in ("en-US", "en", "en-GB"):
        if (localized.get(lang) or {}).get(key):
            return localized[lang][key]
    for entry in localized.values():
        if entry.get(key):
            return entry[key]
    return ""


def compact(indexes):
    """{package: {name, summary, license, categories, versions: [...]}} from parsed index-v1 files.

    `indexes` is [(base url, index dict)]; the same package in several repositories is merged.
    """
    out = {}
    for base, index in indexes:
        apps = {a.get("packageName"): a for a in index.get("apps", [])}
        for package, versions in index.get("packages", {}).items():
            kept = []
            for v in versions:
                try:
                    min_sdk = int(v.get("minSdkVersion", 1))
                except (TypeError, ValueError):
                    continue
                if min_sdk > MAX_MIN_SDK or v.get("hashType", "sha256") != "sha256" or not v.get("apkName"):
                    continue
                kept.append({"code": int(v.get("versionCode", 0)), "name": str(v.get("versionName", "")),
                             "min_sdk": min_sdk, "abis": list(v.get("nativecode") or []), "url": base + v["apkName"],
                             "sha256": v.get("hash", ""), "size": int(v.get("size", 0))})
            if not kept:
                continue
            app = apps.get(package, {})
            updated = int(app.get("lastUpdated") or 0) // 1000
            entry = out.setdefault(package, {"name": package, "summary": "", "license": "", "categories": [],
                                             "updated": -1, "versions": []})
            # The same app in both repositories: the newer description wins, gaps are filled from either
            newer = updated >= entry["updated"]
            for key, value in (("name", _text(app, "name")), ("summary", _text(app, "summary")),
                               ("license", app.get("license", "")), ("categories", app.get("categories", []))):
                if value and (newer or not entry[key] or entry[key] == package):
                    entry[key] = value
            entry["updated"] = max(entry["updated"], updated)
            entry["versions"].extend(kept)
    for entry in out.values():
        # Only the newest version for each (min_sdk, abis) is ever the best pick for some tablet
        seen, kept = set(), []
        for version in sorted(entry["versions"], key=lambda v: -v["code"]):
            key = (version["min_sdk"], tuple(sorted(version["abis"])))
            if key not in seen:
                seen.add(key)
                kept.append(version)
        entry["versions"] = kept
    return out


def _read_index(jar_path):
    with zipfile.ZipFile(jar_path) as archive:
        return json.loads(archive.read("index-v1.json").decode("utf-8"))


def refresh(say=lambda text: None):
    """Download both indexes and rewrite the compact cache. Returns the compact data."""
    parsed = []
    for name, base in REPOS:
        say(f"Downloading the F-Droid {name} index...")
        jar = _download(base + "index-v1.jar", os.path.join(cache_dir(), f"{name}-index-v1.jar"))
        try:
            parsed.append((base, _read_index(jar)))
        except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
            raise FdroidError(f"The F-Droid {name} index could not be read: {exc}") from None
        finally:
            os.remove(jar)
    data = compact(parsed)
    tmp = compact_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump({"time": time.time(), "apps": data}, handle, separators=(",", ":"))
    os.replace(tmp, compact_path())
    return data


def load(say=lambda text: None, max_age=CACHE_SECONDS):
    """The compact index: from the cache when it is fresh, else downloaded (an old cache beats none)."""
    cached = None
    try:
        with open(compact_path(), encoding="utf-8") as handle:
            cached = json.load(handle)
    except (OSError, ValueError):
        pass
    if cached and time.time() - cached.get("time", 0) < max_age:
        return cached["apps"]
    try:
        return refresh(say)
    except FdroidError:
        if cached:
            return cached["apps"]
        raise


def compatible(version, sdk=DEFAULT_SDK, abis=DEFAULT_ABIS):
    if version["min_sdk"] > sdk:
        return False
    return not version["abis"] or bool(set(version["abis"]) & set(abis))


def best(entry, sdk=DEFAULT_SDK, abis=DEFAULT_ABIS):
    for version in entry["versions"]:          # newest first
        if compatible(version, sdk, abis):
            return version
    return None


def category(entry):
    for fdroid_name, ours in CATEGORY_MAP:
        if fdroid_name in entry.get("categories", []):
            return ours
    return "Tools"


def result(package, entry, version):
    return {"id": PREFIX + package, "package": package, "name": entry["name"], "description": entry["summary"],
            "license": entry["license"], "category": category(entry), "kind": "apk", "source": "fdroid",
            "version": version["name"], "version_code": version["code"], "min_sdk": version["min_sdk"],
            "size": version["size"], "sha256": version["sha256"], "url": version["url"]}


def search(query, apps, sdk=DEFAULT_SDK, abis=DEFAULT_ABIS, limit=40):
    """Apps whose name, summary or package matches every word of `query`, best matches first."""
    words = [w for w in str(query).lower().split() if w][:8]
    if not words:
        return []
    scored = []
    for package, entry in apps.items():
        name, summary = entry["name"].lower(), entry["summary"].lower()
        hay = f"{name} {summary} {package.lower()}"
        if not all(w in hay for w in words):
            continue
        version = best(entry, sdk, abis)
        if not version:
            continue
        name_words = set(re.findall(r"[a-z0-9]+", name))
        score = sum(4 if w in name_words else 3 if w in name else 1 for w in words)
        score += (5 if name == " ".join(words) else 0) + (1 if entry["summary"] else 0)
        scored.append((-score, -entry.get("updated", 0), package, entry, version))
    scored.sort(key=lambda row: row[:3])
    return [result(p, e, v) for _s, _u, p, e, v in scored[:limit]]


def resolve(item_id, apps, sdk=DEFAULT_SDK, abis=DEFAULT_ABIS):
    """`fdroid:<package>` -> the newest version that runs on the tablet, or FdroidError."""
    package = item_id[len(PREFIX):] if item_id.startswith(PREFIX) else item_id
    entry = apps.get(package)
    if not entry:
        raise FdroidError(f"F-Droid has no app called {package}.")
    version = best(entry, sdk, abis)
    if not version:
        raise FdroidError(f"No version of {entry['name']} on F-Droid runs on Android with API level {sdk}.")
    return result(package, entry, version)


def apk_path(sha256):
    return os.path.join(config.config_dir(), "cache", "apks", sha256 + ".apk")


def _drop_old_apks(folder):
    """The cache only bridges an install (or a retry): downloads older than a day are deleted."""
    try:
        for name in os.listdir(folder):
            path = os.path.join(folder, name)
            if time.time() - os.path.getmtime(path) > CACHE_SECONDS:
                os.remove(path)
    except OSError:
        pass


def fetch_apk(url, sha256, say=lambda text: None):
    """The APK in the PC's cache (keyed by checksum), downloaded and checked when missing."""
    if not sha256 or len(sha256) != 64:
        raise FdroidError("No checksum for this app; refusing to download it.")
    path = apk_path(sha256)
    _drop_old_apks(os.path.dirname(path))
    if os.path.exists(path):
        return path
    say(f"Downloading {os.path.basename(url)}...")
    return _download(url, path, sha256)
