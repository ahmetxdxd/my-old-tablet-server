"""Paths, environment and the settings file of the tablet server.

load_config() is called on nearly every request, so the parsed file is cached and only read
again when it changed on disk (a new inode, size or modification time).
"""

import copy
import json
import os
import threading

PORT = int(os.environ.get("TABLET_PANEL_PORT", "5057"))
AGENT_PORT = 5056
FILES_DIR = os.environ.get("TABLET_FILES_DIR", "")
CONFIG_PATH = os.environ.get("TABLET_PANEL_CONFIG") or (
    os.path.join(FILES_DIR, "etc", "tablet-panel", "config.json") if FILES_DIR else "/etc/tablet-panel/config.json")
DROP_DIR = os.environ.get("TABLET_DROP_DIR", "/sdcard/MyTabletServer")
APP_VERSION = os.environ.get("TABLET_APP_VERSION", "")
API_VERSION = 3

_lock = threading.Lock()
_cache = {"key": None, "data": {}}


def _file_key():
    try:
        st = os.stat(CONFIG_PATH)
    except OSError:
        return None
    return (st.st_ino, st.st_size, st.st_mtime_ns)


def load_config():
    """The settings as a fresh dict the caller may change."""
    key = _file_key()
    with _lock:
        if key is None:
            _cache.update(key=None, data={})
        elif key != _cache["key"]:
            try:
                with open(CONFIG_PATH, encoding="utf-8") as fh:
                    data = json.load(fh)
                _cache.update(key=key, data=data if isinstance(data, dict) else {})
            except (OSError, ValueError):
                _cache.update(key=None, data={})
        return copy.deepcopy(_cache["data"])


def save_config(cfg):
    with _lock:
        os.makedirs(os.path.dirname(CONFIG_PATH), mode=0o700, exist_ok=True)
        tmp = CONFIG_PATH + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, indent=2)
        os.replace(tmp, CONFIG_PATH)
        _cache.update(key=_file_key(), data=copy.deepcopy(cfg))


def update_config(**values):
    cfg = load_config()
    cfg.update(values)
    save_config(cfg)
    return cfg


def private_dir(*parts):
    """A 0700 folder under the app's files directory (secrets and staging live here)."""
    base = FILES_DIR or os.path.dirname(CONFIG_PATH)
    path = os.path.join(base, *parts)
    os.makedirs(path, mode=0o700, exist_ok=True)
    os.chmod(path, 0o700)
    return path
