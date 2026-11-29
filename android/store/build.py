#!/usr/bin/env python3
"""
Builds the offline package store (run on a PC by whoever prepares a release).

  runtime/python-armv7.tar.gz   Alpine's Python, runnable without root or chroot
  runtime/numpy-armv7.tar.gz    numpy, for the on-device wake word
  runtime/busybox-armv7         static busybox: unpacks the above on a stock tablet
  hermes/hermes-agent-*.tar.gz  Hermes Agent, source layout (upstream does not support wheels)
  hermes/wheels/*.whl           its core libraries for armv7 / musl / Python 3.14
  catalog.json                  everything installable, with versions and checksums

Only downloads and packs: nothing fetched here is executed.

    python3 android/store/build.py [--hermes-repo ~/.hermes/hermes-agent] [--hermes-tag v0.22.5]
"""

import argparse
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
ALPINE = "https://dl-cdn.alpinelinux.org/alpine/v3.24/{repo}/armv7/"
REPO_REF_FILE = os.path.join(REPO, "VERSION")

# Hermes' core dependencies, pinned to its own pyproject. Left out because they have no armv7/musl
# wheel and only serve optional features: cryptography, Pillow, browser-harness, firecrawl-anydoc,
# watchfiles, httptools (media tools and speed-ups for the web server). Hermes' gateway does need
# fastapi and uvicorn: `hermes -z` dials it even for a single question.
HERMES_WHEELS = """
openai==2.24.0
certifi==2026.10.19
truststore==0.10.4
python-dotenv==1.2.2
fire==0.7.1
httpx[socks]==0.28.1
rich==14.3.3
tenacity==9.1.4
tomli-w==1.2.0
ruamel.yaml==0.18.16
ruamel.yaml.clib==0.2.15
requests==2.33.0
jinja2==3.1.6
pydantic==2.13.4
prompt_toolkit==3.0.52
croniter==6.0.0
snowballstemmer==3.1.1
packaging==26.0
Markdown==3.10.2
PyJWT==2.15.1
urllib3>=2.8.0,<3
psutil==7.2.2
websockets==15.0.1
pathspec==1.1.1
ptyprocess>=0.7.0,<1
fastapi>=0.104.0,<1
uvicorn>=0.31.0,<1
python-multipart>=0.0.9,<1
PyYAML
edge-tts
aiohttp
""".split("\n")
HERMES_TREE = ["agent", "tools", "hermes_cli", "gateway", "tui_gateway", "cron", "acp_adapter", "plugins",
               "providers", "hermes_platform", "pm", "skills", "locales"]
STRIP_FROM_RUNTIME = ("usr/lib/python3.14/test", "usr/lib/python3.14/idlelib", "usr/lib/python3.14/tkinter",
                      "usr/include", "usr/share/terminfo", "usr/lib/python3.14/ensurepip")

# Open-source helper apps pinned to one exact build, downloaded from where its makers (or F-Droid) publish
# it when someone installs it: (id, name, category, icon, file name, package, version, license, min_sdk,
# description, url, sha256, size). The file name is what the tablet keeps a copy under.
PINNED_APKS = [
    ("vlc", "VLC", "Media", "🎬", "vlc.apk", "org.videolan.vlc", "2.0.6", "GPL-2.0-or-later", 8, "Video and music player",
     "https://get.videolan.org/vlc-android/2.0.6/VLC-Android-2.0.6-ARMv7.apk",
     "9979ac8e8174b5af381780f5a8b45365e0e9b8802a59856617180457c5c14f6f", 16876349),
    ("lightning", "Lightning Browser", "Internet", "🌍", "lightning.apk", "acr.browser.lightning", "4.4.1", "MPL-2.0", 14,
     "Light web browser with an ad blocker", "https://f-droid.org/archive/acr.browser.lightning_90.apk",
     "51268879a99bac4fd16cf7fe6022b25c5d7930bd658c632baec5522afc27a488", 2351482),
    ("skytube", "SkyTube Extra", "Media", "📺", "skytube.apk", "free.rm.skytube.extra", "2.999", "GPL-3.0-or-later", 19,
     "YouTube client that still works on KitKat",
     "https://github.com/SkyTubeTeam/SkyTube/releases/download/v2.999/SkyTube-Extra-2.999.apk",
     "20b2d6420c4c51591b926160180847094344ecc0bf9b49b10ea38fb80fdb7fc1", 10764959),
    ("bvnc", "bVNC", "Tools", "💻", "bvnc.apk", "com.iiordanov.freebVNC", "5.1.0", "GPL-3.0-or-later", 14,
     "Second-screen / remote desktop client",
     "https://github.com/iiordanov/remote-desktop-clients/releases/download/v5.1.0/freebVNC-v5.1.0_1-final.apk",
     "3838fec5ef13c27cdb8d1747661968cc3b9483af6c5291a341bcbaad0e2ce203", 18573246),
    ("snapclient", "Snapcast", "Media", "🔊", "snapclient.apk", "de.badaix.snapcast", "0.15.1", "GPL-3.0-or-later", 16,
     "Use the tablet as a speaker", "https://github.com/snapcast/snapdroid/releases/download/v0.15.1/Snapcast_0.15.1.apk",
     "31ace258f74a2d8528cf5a75d737cec63aac01411cc32783c83b836079d1ec3e", 3117770),
    ("terminal", "Terminal Emulator", "Tools", "📟", "terminal-emulator.apk", "jackpal.androidterm", "1.0.70", "Apache-2.0", 4,
     "Linux console", "https://f-droid.org/archive/jackpal.androidterm_72.apk",
     "95095176ca3fa421102352ecaea0fffb6d13527db023967a7cfa280f7bc05cb5", 568339),
]
# Open-source apps from F-Droid that still run on Android 4.4 (ARMv7). `build.py --fdroid` pins the
# newest such version of each, with its size and SHA-256, from F-Droid's index.
FDROID_APPS = [
    ("transistor", "org.y20k.transistor", "Media", "📻", "Internet radio with a simple station list"),
    ("antennapod", "de.danoeh.antennapod", "Media", "🎧", "Podcast player"),
    ("kore", "org.xbmc.kore", "Media", "📡", "Remote control for Kodi"),
    ("fennec", "org.mozilla.fennec_fdroid", "Internet", "🌐", "Firefox-based browser"),
    ("k9", "com.fsck.k9", "Internet", "✉", "E-mail client"),
    ("telegram", "org.telegram.messenger", "Internet", "✈", "Telegram FOSS messenger"),
    ("wikipedia", "org.wikipedia", "Internet", "📖", "Wikipedia"),
    ("kiwix", "org.kiwix.kiwixmobile", "Internet", "📚", "Wikipedia and other sites offline"),
    ("kdeconnect", "org.kde.kdeconnect_tp", "Internet", "🔗", "Share files and the clipboard with the PC"),
    ("connectbot", "org.connectbot", "Internet", "🔌", "SSH client"),
    ("nextcloud", "com.nextcloud.client", "Internet", "☁", "Nextcloud files"),
    ("fdroid", "org.fdroid.fdroid", "Tools", "📦", "The F-Droid app store itself"),
    ("amaze", "com.amaze.filemanager", "Tools", "📁", "File manager"),
    ("opencamera", "net.sourceforge.opencamera", "Tools", "📷", "Camera app"),
    ("markor", "net.gsantner.markor", "Tools", "📝", "Notes and to-do lists in plain text"),
    ("keepassdx", "com.kunzisoft.keepass.libre", "Tools", "🔐", "Password manager"),
    ("barcode", "com.google.zxing.client.android", "Tools", "🔳", "QR and barcode scanner"),
    ("calculator", "com.simplemobiletools.calculator", "Tools", "🔢", "Calculator"),
    ("gallery", "com.simplemobiletools.gallery", "Tools", "🌅", "Photo gallery"),
    ("clock", "com.simplemobiletools.clock", "Tools", "⏰", "Clock, alarm, timer and stopwatch"),
    ("syncthing", "com.nutomic.syncthingandroid", "Tools", "🔄", "Keep folders in sync with the PC"),
    ("osmand", "net.osmand.plus", "Tools", "🚩", "Offline maps and navigation"),
    ("2048", "com.uberspot.a2048", "Games", "🎲", "The 2048 puzzle"),
    ("frozenbubble", "org.jfedor.frozenbubble", "Games", "🔵", "Bubble shooter"),
    ("pixeldungeon", "com.shatteredpixel.shatteredpixeldungeon", "Games", "⚔", "Roguelike dungeon crawler"),
    ("luanti", "net.minetest.minetest", "Games", "🌲", "Block building game (Minetest)"),
    ("solitaire", "de.tobiasbielefeld.solitaire", "Games", "🃏", "Solitaire collection"),
    ("blockinger", "org.blockinger.game", "Games", "🔲", "Falling blocks"),
    ("ppsspp", "org.ppsspp.ppsspp", "Games", "🎮", "PSP emulator"),
    ("retroarch", "com.retroarch", "Games", "👾", "Emulators for old consoles"),
]
FDROID_SDK = 19


# Pure-Python wheels the tablet installs into its runtime straight from PyPI (no pip needed).
YTDLP_WHEEL = {
    "path": "yt_dlp-2026.10.26-py3-none-any.whl",
    "url": "https://files.pythonhosted.org/packages/7f/3d/16ea7d5638cf585991f2c5705e8083688dde633d32d0871f2404e0f4d827/"
           "yt_dlp-2026.10.26-py3-none-any.whl",
    "sha256": "a05c5b5d8562f7e8a62f5334348b406af4930d56d3a65f8021d14af0e22339ae", "size": 3186201,
}
ROOTFS_FILE = "android/store/runtime/alpine-minirootfs-3.24.2-armv7.tar.gz"
PROOT_FILE = "android/store/runtime/proot-armv7"       # rebuilt by runtime/proot/build.py


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def entry(path):
    return {"path": os.path.relpath(path, REPO).replace(os.sep, "/"), "sha256": sha256(path),
            "size": os.path.getsize(path)}


# ---- Alpine -------------------------------------------------------------------------
def alpine_index():
    packages, provides = {}, {}
    for repo in ("community", "main"):
        raw = urllib.request.urlopen(ALPINE.format(repo=repo) + "APKINDEX.tar.gz", timeout=60).read()
        data = gzip.GzipFile(fileobj=io.BytesIO(raw)).read()
        with tarfile.open(fileobj=io.BytesIO(data), ignore_zeros=True) as tf:
            text = tf.extractfile("APKINDEX").read().decode()
        for block in text.split("\n\n"):
            record = dict(line.split(":", 1) for line in block.splitlines() if ":" in line)
            if "P" in record:
                record["repo"] = repo
                packages[record["P"]] = record
    for name, record in packages.items():
        provides.setdefault(name, name)
        for item in record.get("p", "").split():
            provides.setdefault(re.split(r"[=<>~]", item)[0], name)
    return packages, provides


def alpine_resolve(roots, packages, provides, already=()):
    wanted, seen = list(roots), set(already)
    result = []
    while wanted:
        dep = re.split(r"[=<>~]", wanted.pop())[0]
        if dep.startswith("!"):
            continue
        name = provides.get(dep)
        if not name or name in seen:
            continue
        seen.add(name)
        result.append(name)
        wanted += packages[name].get("D", "").split()
    return result


def alpine_unpack(names, packages, cache, root):
    for name in sorted(names):
        record = packages[name]
        filename = f"{name}-{record['V']}.apk"
        path = os.path.join(cache, filename)
        if not os.path.exists(path):
            urllib.request.urlretrieve(ALPINE.format(repo=record["repo"]) + filename, path)
        # Each .apk is a concatenation of gzip streams; tar stops at the first without -i
        subprocess.run(["tar", "-xzf", path, "-C", root, "--exclude=.PKGINFO", "--exclude=.SIGN*",
                        "--exclude=.pre-*", "--exclude=.post-*", "--exclude=.trigger"],
                       check=True, stderr=subprocess.DEVNULL)


def pack(root, output):
    subprocess.run(["tar", "--owner=0", "--group=0", "--sort=name", "--mtime=2026-01-01", "-C", root, "-czf", output, "."],
                   check=True, env={**os.environ, "GZIP": "-9n"})


def build_runtime(cache):
    packages, provides = alpine_index()
    folder = os.path.join(HERE, "runtime")
    os.makedirs(folder, exist_ok=True)

    names = alpine_resolve(["python3", "ca-certificates-bundle"], packages, provides)
    with tempfile.TemporaryDirectory() as root:
        alpine_unpack(names, packages, cache, root)
        for rel in STRIP_FROM_RUNTIME:
            shutil.rmtree(os.path.join(root, rel), ignore_errors=True)
        pack(root, os.path.join(folder, "python-armv7.tar.gz"))

    extra = alpine_resolve(["py3-numpy"], packages, provides, already=names)
    with tempfile.TemporaryDirectory() as root:
        alpine_unpack(extra, packages, cache, root)
        pack(root, os.path.join(folder, "numpy-armv7.tar.gz"))

    with tempfile.TemporaryDirectory() as root:
        alpine_unpack(["busybox-static"], packages, cache, root)
        shutil.copy(os.path.join(root, "bin", "busybox.static"), os.path.join(folder, "busybox-armv7"))
    return packages["python3"]["V"].split("-")[0], packages["py3-numpy"]["V"].split("-")[0]


# ---- Hermes -------------------------------------------------------------------------
def build_hermes(repo, tag):
    folder = os.path.join(HERE, "hermes")
    # A few armv7 wheels (psutil, PyYAML, jiter, ruamel.yaml.clib) are not on PyPI for this platform: they
    # were built once and live in hermes/wheels. Keep them aside so pip can find them again below.
    local = tempfile.mkdtemp(prefix="hermes-local-wheels-")
    old_wheels = os.path.join(folder, "wheels")
    if os.path.isdir(old_wheels):
        for name in os.listdir(old_wheels):
            if name.endswith("linux_armv7l.whl"):
                shutil.copy(os.path.join(old_wheels, name), local)
    shutil.rmtree(folder, ignore_errors=True)
    os.makedirs(os.path.join(folder, "wheels"))
    version = tag.lstrip("v")
    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, "src")
        os.makedirs(src)
        # From the tag, so local edits in the PC's checkout can never end up in a release
        archive = subprocess.run(["git", "-C", repo, "archive", tag], check=True, stdout=subprocess.PIPE).stdout
        with tarfile.open(fileobj=io.BytesIO(archive)) as tf:
            tf.extractall(src, filter="data")
        modules = [n for n in os.listdir(src) if n.endswith(".py") and "scratch" not in n and n != "setup.py"]
        keep = ["LICENSE", "pyproject.toml"] + modules + [d for d in HERMES_TREE if os.path.isdir(os.path.join(src, d))]
        output = os.path.join(folder, f"hermes-agent-{version}.tar.gz")
        subprocess.run(["tar", "--exclude=__pycache__", "--exclude=*.pyc", "--exclude=node_modules", "--exclude=tests",
                        "--owner=0", "--group=0", "--sort=name", "-C", src, "-czf", output, *keep], check=True,
                       env={**os.environ, "GZIP": "-9n"})
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as reqs:
        reqs.write("\n".join(line for line in HERMES_WHEELS if line))
    subprocess.run([sys.executable, "-m", "pip", "download", "-q", "--dest", os.path.join(folder, "wheels"),
                    "--only-binary=:all:", "--platform", "musllinux_1_2_armv7l", "--platform", "musllinux_1_1_armv7l",
                    "--platform", "linux_armv7l", "--implementation", "cp", "--python-version", "3.14",
                    "--abi", "cp314", "--abi", "abi3", "--abi", "none", "--find-links", local, "-r", reqs.name],
                   check=True)
    os.remove(reqs.name)
    shutil.rmtree(local, ignore_errors=True)
    return version


# ---- catalog ------------------------------------------------------------------------
def fdroid_catalog_items():
    """FDROID_APPS resolved against F-Droid's index: the newest version that runs on Android 4.4."""
    sys.path.insert(0, os.path.join(REPO, "pc-core"))
    from mytablet import fdroid
    apps = fdroid.load(say=print)
    items = []
    for item_id, package, category, icon, description in FDROID_APPS:
        found = fdroid.resolve(package, apps, sdk=FDROID_SDK)
        items.append({"id": item_id, "name": found["name"], "category": category, "icon": icon, "kind": "apk",
                      "source": "fdroid", "package": package, "version": found["version"],
                      "description": description, "license": found["license"], "min_sdk": found["min_sdk"],
                      "files": [{"path": os.path.basename(found["url"]), "url": found["url"],
                                 "sha256": found["sha256"], "size": found["size"]}]})
    return items


def build_catalog(hermes_version_, python_version, numpy_version, fdroid_items):
    with open(REPO_REF_FILE, encoding="utf-8") as fh:
        ref = "v" + fh.read().strip()
    hermes_folder = os.path.join(HERE, "hermes")
    hermes_files = [entry(os.path.join(hermes_folder, f"hermes-agent-{hermes_version_}.tar.gz"))]
    wheels = os.path.join(hermes_folder, "wheels")
    hermes_files += [entry(os.path.join(wheels, name)) for name in sorted(os.listdir(wheels))]
    runtime = os.path.join(HERE, "runtime")
    items = [
        {"id": "hermes", "name": "Hermes Agent", "category": "AI", "kind": "hermes", "version": hermes_version_,
         "default": True, "description": "The AI agent behind Jarvis: tools, memory, messaging gateway.",
         "license": "MIT", "files": hermes_files},
        {"id": "python", "name": "Python runtime", "category": "System", "kind": "runtime", "version": python_version,
         "description": "Runs the panel and Hermes on tablets without root.", "license": "PSF",
         "files": [entry(os.path.join(runtime, "python-armv7.tar.gz")), entry(os.path.join(runtime, "busybox-armv7"))]},
        {"id": "numpy", "name": "Wake word engine", "category": "AI", "kind": "runtime", "version": numpy_version,
         "description": "numpy, for \"Hey Jarvis\" on tablets without root.", "license": "BSD",
         "files": [entry(os.path.join(runtime, "numpy-armv7.tar.gz"))]},
    ]
    for (item_id, name, category, icon, file_name, package, version, license_, min_sdk, description, url, sha,
         size) in PINNED_APKS:
        items.append({"id": item_id, "name": name, "category": category, "icon": icon, "kind": "apk",
                      "source": "fdroid" if url.startswith("https://f-droid.org/") else "web", "helper": True,
                      "package": package, "version": version, "description": description, "license": license_,
                      "min_sdk": min_sdk, "files": [{"path": file_name, "url": url, "sha256": sha, "size": size}]})
    items += fdroid_items
    items.append({"id": "yt-dlp", "name": "yt-dlp", "category": "Media", "kind": "wheel", "module": "yt_dlp",
                  "version": YTDLP_WHEEL["path"].split("-")[1], "license": "Unlicense",
                  "description": "Lets `tablet yt`, `watch` and `anime play` find the stream of a YouTube link.",
                  "files": [dict(YTDLP_WHEEL)]})
    items.append({"id": "rootfs", "name": "Linux root filesystem", "category": "System", "kind": "rootfs",
                  "version": os.path.basename(ROOTFS_FILE).split("-")[2], "license": "Alpine Linux (various)",
                  "description": "Alpine mini root filesystem and proot for the optional Linux component.",
                  "files": [entry(os.path.join(REPO, ROOTFS_FILE)), entry(os.path.join(REPO, PROOT_FILE))]})
    order = ["AI", "Media", "Internet", "Tools", "Games", "System"]
    items.sort(key=lambda item: order.index(item["category"]))  # stable: keeps the lists' order inside each
    with open(os.path.join(HERE, "catalog.json"), "w", encoding="utf-8") as fh:
        json.dump({"version": 2, "ref": ref, "items": items}, fh, indent=1, ensure_ascii=False)
        fh.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--hermes-repo", default=os.path.expanduser("~/.hermes/hermes-agent"))
    parser.add_argument("--hermes-tag", default="v0.22.5")
    parser.add_argument("--catalog-only", action="store_true", help="only refresh checksums and the version reference")
    parser.add_argument("--fdroid", action="store_true", help="with --catalog-only: also re-pin the F-Droid apps")
    parser.add_argument("--cache", default=os.path.join(tempfile.gettempdir(), "tablet-store-cache"))
    args = parser.parse_args()
    version = args.hermes_tag.lstrip("v")
    with open(os.path.join(HERE, "catalog.json"), encoding="utf-8") as fh:
        old_items = json.load(fh)["items"]
    old = {i["id"]: i for i in old_items}
    fdroid_ids = {a[0] for a in FDROID_APPS}
    kept_fdroid = [i for i in old_items if i.get("source") == "fdroid" and i["id"] in fdroid_ids]
    fdroid_items = fdroid_catalog_items() if args.fdroid or len(kept_fdroid) != len(fdroid_ids) else kept_fdroid
    if args.catalog_only:
        build_catalog(version, old["python"]["version"], old["numpy"]["version"], fdroid_items)
        return
    os.makedirs(args.cache, exist_ok=True)
    python_version, numpy_version = build_runtime(args.cache)
    build_hermes(args.hermes_repo, args.hermes_tag)
    build_catalog(version, python_version, numpy_version, fdroid_items)


if __name__ == "__main__":
    main()
