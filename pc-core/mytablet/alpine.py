"""Alpine packages for the tablet's Linux, fetched by the PC for tablets without Wi-Fi.

The PC reads Alpine's package index, works out everything the wanted packages depend on and
downloads those files into its cache. Each file is checked against the index: an APK's control
section must hash to the index's `C:` value. The tablet's apk then checks every package's
signature against the Alpine keys of its own root filesystem before it installs anything.
"""

import base64
import hashlib
import io
import os
import tarfile
import urllib.request
import zlib

from . import config

RELEASE = "v3.24"
ARCH = "armv7"
MIRROR = "https://dl-cdn.alpinelinux.org/alpine/"
REPOS = ("main", "community")
BASE_PACKAGES = ("openssh-server", "bash", "tmux", "nano")
MAX_PACKAGES = 400
CHUNK = 256 * 1024


class AlpineError(Exception):
    pass


def cache_dir():
    return os.path.join(config.config_dir(), "cache", "alpine", RELEASE, ARCH)


def _get(url):
    if not url.startswith("https://"):
        raise AlpineError("Refusing a download that is not https.")
    request = urllib.request.Request(url, headers={"User-Agent": "my-tablet-server"})
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return response.read()
    except OSError as exc:
        raise AlpineError(f"Could not download {url.rsplit('/', 1)[-1]}: {getattr(exc, 'reason', exc)}") from None


def parse_index(text, repo):
    """APKINDEX text -> [{name, version, file, checksum, size, depends, provides, priority, repo}]."""
    packages, current = [], {}
    for line in text.splitlines() + [""]:
        if not line.strip():
            if current.get("P") and current.get("V"):
                packages.append({
                    "name": current["P"], "version": current["V"], "repo": repo,
                    "file": f"{current['P']}-{current['V']}.apk", "checksum": current.get("C", ""),
                    "size": int(current.get("S") or 0), "priority": int(current.get("k") or 0),
                    "depends": current.get("D", "").split(), "provides": current.get("p", "").split()})
            current = {}
            continue
        if len(line) > 2 and line[1] == ":":
            current[line[0]] = line[2:]
    return packages


def load_index():
    """Every package of main and community, from Alpine (the index is small; it is not cached)."""
    packages = []
    for repo in REPOS:
        data = _get(f"{MIRROR}{RELEASE}/{repo}/{ARCH}/APKINDEX.tar.gz")
        try:
            with tarfile.open(fileobj=io.BytesIO(data)) as tar:
                text = tar.extractfile("APKINDEX").read().decode("utf-8", "replace")
        except (tarfile.TarError, KeyError, AttributeError) as exc:
            raise AlpineError(f"Alpine's {repo} index could not be read: {exc}") from None
        packages += parse_index(text, repo)
    return packages


def _token_name(token):
    """`so:libc.musl-armv7.so.1=1` / `bash>=5` / `cmd:ssh` -> the bare name apk matches on."""
    for sep in ("<", ">", "=", "~"):
        token = token.split(sep, 1)[0]
    return token


def resolve(wanted, packages):
    """The wanted packages and everything they need, each once, dependencies first."""
    by_name, providers = {}, {}
    for pkg in packages:
        by_name.setdefault(pkg["name"], pkg)
        for token in pkg["provides"]:
            providers.setdefault(_token_name(token), []).append(pkg)
    for name in providers:
        providers[name].sort(key=lambda p: -p["priority"])

    order, seen = [], set()

    def pick(token):
        name = _token_name(token)
        return by_name.get(name) or (providers.get(name) or [None])[0]

    def visit(token, chain):
        if token.startswith("!"):
            return
        pkg = pick(token)
        if pkg is None:
            raise AlpineError(f"No Alpine package provides {token} (needed by {chain or 'you'}).")
        if pkg["name"] in seen:
            return
        seen.add(pkg["name"])
        if len(seen) > MAX_PACKAGES:
            raise AlpineError("Too many dependencies; refusing.")
        for dep in pkg["depends"]:
            visit(dep, pkg["name"])
        order.append(pkg)

    for name in wanted:
        if name not in by_name:
            raise AlpineError(f"Alpine {RELEASE} has no package called {name}.")
        visit(name, "")
    return order


def control_checksum(data):
    """apk's identity of a package file: SHA-1 of its control section (the second gzip stream)."""
    streams, rest = [], data
    while rest and len(streams) < 2:
        d = zlib.decompressobj(16 + zlib.MAX_WBITS)
        try:
            d.decompress(rest)
        except zlib.error:
            raise AlpineError("Not an Alpine package file.") from None
        used = len(rest) - len(d.unused_data)
        streams.append(rest[:used])
        rest = d.unused_data
    if len(streams) < 2:
        raise AlpineError("Not an Alpine package file.")
    return "Q1" + base64.b64encode(hashlib.sha1(streams[1]).digest()).decode()


def fetch(pkg, say=lambda text: None):
    """The package file in the PC's cache, downloaded and checked when missing or wrong."""
    os.makedirs(cache_dir(), exist_ok=True)
    path = os.path.join(cache_dir(), pkg["file"])
    if os.path.exists(path):
        with open(path, "rb") as fh:
            if control_checksum(fh.read()) == pkg["checksum"]:
                return path
    say(f"Downloading {pkg['file']}...")
    data = _get(f"{MIRROR}{RELEASE}/{pkg['repo']}/{ARCH}/{pkg['file']}")
    if control_checksum(data) != pkg["checksum"]:
        raise AlpineError(f"{pkg['file']} does not match Alpine's index; it was not kept.")
    tmp = path + ".part"
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)
    return path


def download(wanted=BASE_PACKAGES, say=lambda text: None):
    """-> paths of the package files for `wanted` and their dependencies, all checked."""
    say(f"Reading Alpine {RELEASE}'s package index...")
    chosen = resolve(list(wanted), load_index())
    return [fetch(pkg, say) for pkg in chosen]
