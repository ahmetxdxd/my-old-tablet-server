"""The panel layout: pages of widgets on a 12 x 6 grid, stored on the tablet so the panel works without the PC.

The widget catalog (panel/widgets.json) and the templates (panel/templates.json) are the single source of
truth for the panel, this module and the PC editor. Everything that comes in (from the PC editor, the CLI
or a template) goes through validate(), which drops what it does not know and refuses what it cannot fix.
"""

import copy
import json
import os
import re
import threading
import time

import config
from common import ValidationError

HERE = os.path.dirname(os.path.abspath(__file__))
PANEL_DIR = os.path.join(HERE, "panel")
COLS, ROWS = 12, 6
MAX_PAGES = 30
MAX_WIDGETS = 24
MAX_TEXT = 2000
MAX_LAYOUT_BYTES = 256 * 1024
MAX_STATE_BYTES = 8 * 1024
PREVIEW_SECONDS = 300
LAYOUT_VERSION = 1
ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
STATE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")   # widget ids, and "<stack id>-<type>" inside a stack
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
THEMES = ("dark", "amoled", "light", "midnight", "nord", "forest", "sunset", "paper", "contrast", "terminal")
TEXT_SIZES = ("small", "normal", "large", "xlarge")
CORNERS = ("round", "soft", "square")
SETTINGS_DEFAULTS = {
    "theme": "dark", "accent": "#2dd4bf", "home_timeout": 180, "clock24": True, "burn_in": True, "lite": False,
    "lite_auto": True,        # lite mode by itself on tablets with under 1 GB of memory
    "volume_keys": True, "text_size": "normal", "corners": "round",
    "night": {"enabled": False, "from": "23:00", "to": "07:00", "dim": 25},
    "tools_hidden": [], "tools_order": [],      # Tools & settings: hidden tools, and the ones moved to the top
}

_lock = threading.Lock()
_catalog_cache = {}
_preview = {"layout": None, "until": 0.0}
_revision = {"n": int(time.time())}
_listeners = []


# --------------------------------------------------------------------------------------
# Catalog
# --------------------------------------------------------------------------------------
def _read_json(name):
    if name not in _catalog_cache:
        with open(os.path.join(PANEL_DIR, name), encoding="utf-8") as fh:
            _catalog_cache[name] = json.load(fh)
    return _catalog_cache[name]


def catalog():
    return _read_json("widgets.json")


def widget_types():
    return {w["id"]: w for w in catalog()["widgets"]}


def templates():
    return {t["id"]: t for t in _read_json("templates.json")["templates"]}


def tool_ids():
    return {t["id"] for t in _read_json("tools.json")["tools"]}


# --------------------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------------------
def _text(value, limit=80, default=""):
    if value is None:
        return default
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", str(value))
    return text[:limit]


def _clean_option(spec, value):
    """One option value against its spec, or the default when it does not fit."""
    kind, default = spec["type"], spec.get("default")
    if kind == "bool":
        return value if isinstance(value, bool) else default
    if kind == "int":
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            return default
        try:
            number = int(value)
        except ValueError:
            return default
        return max(spec.get("min", number), min(spec.get("max", number), number))
    if kind == "select":
        return value if value in spec["values"] else default
    if kind == "multi":
        if not isinstance(value, list):
            return list(default or [])
        return [v for v in value if v in spec["values"]][:len(spec["values"])]
    if kind == "tool":
        return value if isinstance(value, str) and value in tool_ids() else default
    if kind in ("text", "textarea"):
        return _text(value, MAX_TEXT if kind == "textarea" else 200, default or "")
    return default


def clean_options(type_id, options):
    spec = widget_types()[type_id]
    options = options if isinstance(options, dict) else {}
    return {o["key"]: _clean_option(o, options.get(o["key"], o.get("default"))) for o in spec["options"]}


def _clean_widget(raw, used_ids, index):
    if not isinstance(raw, dict):
        raise ValidationError("a widget must be an object")
    type_id = raw.get("type")
    types = widget_types()
    if type_id not in types:
        raise ValidationError(f"unknown widget type: {type_id!r}")
    spec = types[type_id]
    try:
        x, y, w, h = (int(raw.get(k, d)) for k, d in (("x", 0), ("y", 0), ("w", spec["w"]), ("h", spec["h"])))
    except (TypeError, ValueError):
        raise ValidationError(f"{type_id}: position and size must be whole numbers")
    w, h = max(spec["minW"], min(COLS, w)), max(spec["minH"], min(ROWS, h))
    if not (0 <= x and 0 <= y and x + w <= COLS and y + h <= ROWS):
        raise ValidationError(f"{spec['title']} does not fit on the 12 x 6 grid (x={x}, y={y}, w={w}, h={h})")
    wid = raw.get("id")
    if not isinstance(wid, str) or not ID_RE.match(wid) or wid in used_ids:
        wid = f"w{index}"
        while wid in used_ids:
            index += 1
            wid = f"w{index}"
    used_ids.add(wid)
    return {"id": wid, "type": type_id, "x": x, "y": y, "w": w, "h": h, "options": clean_options(type_id, raw.get("options"))}


def overlaps(a, b):
    return a["x"] < b["x"] + b["w"] and b["x"] < a["x"] + a["w"] and a["y"] < b["y"] + b["h"] and b["y"] < a["y"] + a["h"]


def _clean_page(raw, used_page_ids, used_widget_ids, index):
    if not isinstance(raw, dict):
        raise ValidationError("a page must be an object")
    pid = raw.get("id")
    if not isinstance(pid, str) or not ID_RE.match(pid) or pid in used_page_ids:
        pid = f"page{index}"
        while pid in used_page_ids:
            index += 1
            pid = f"page{index}"
    used_page_ids.add(pid)
    widgets_in = raw.get("widgets") or []
    if not isinstance(widgets_in, list):
        raise ValidationError("widgets must be a list")
    if len(widgets_in) > MAX_WIDGETS:
        raise ValidationError(f"a page holds at most {MAX_WIDGETS} widgets")
    widgets = []
    for n, item in enumerate(widgets_in):
        widget = _clean_widget(item, used_widget_ids, len(used_widget_ids) + n + 1)
        for other in widgets:
            if overlaps(widget, other):
                raise ValidationError(f"on page {raw.get('title') or pid}: {widget['type']} overlaps {other['type']}")
        widgets.append(widget)
    return {"id": pid, "title": _text(raw.get("title"), 40, "Page") or "Page", "icon": _text(raw.get("icon"), 8, ""),
            "hidden": bool(raw.get("hidden", False)), "widgets": widgets}


def _clean_settings(raw):
    raw = raw if isinstance(raw, dict) else {}
    out = copy.deepcopy(SETTINGS_DEFAULTS)
    if raw.get("theme") in THEMES:
        out["theme"] = raw["theme"]
    if isinstance(raw.get("accent"), str) and COLOR_RE.match(raw["accent"]):
        out["accent"] = raw["accent"].lower()
    if raw.get("text_size") in TEXT_SIZES:
        out["text_size"] = raw["text_size"]
    if raw.get("corners") in CORNERS:
        out["corners"] = raw["corners"]
    for key in ("clock24", "burn_in", "lite", "lite_auto", "volume_keys"):
        if isinstance(raw.get(key), bool):
            out[key] = raw[key]
    timeout = raw.get("home_timeout")
    if isinstance(timeout, int) and not isinstance(timeout, bool) and 0 <= timeout <= 3600:
        out["home_timeout"] = timeout
    night = raw.get("night") if isinstance(raw.get("night"), dict) else {}
    if isinstance(night.get("enabled"), bool):
        out["night"]["enabled"] = night["enabled"]
    for key in ("from", "to"):
        if isinstance(night.get(key), str) and TIME_RE.match(night[key]):
            out["night"][key] = night[key]
    dim = night.get("dim")
    if isinstance(dim, int) and not isinstance(dim, bool) and 5 <= dim <= 100:
        out["night"]["dim"] = dim
    known = tool_ids()
    for key in ("tools_hidden", "tools_order"):
        if isinstance(raw.get(key), list):
            seen = []
            for tool in raw[key]:
                if isinstance(tool, str) and tool in known and tool not in seen:
                    seen.append(tool)
            out[key] = seen
    return out


def validate(layout):
    """A cleaned copy of `layout`. Raises ValidationError with a message a person can act on."""
    if not isinstance(layout, dict):
        raise ValidationError("the layout must be an object")
    if len(json.dumps(layout)) > MAX_LAYOUT_BYTES:
        raise ValidationError("the layout is too large")
    pages_in = layout.get("pages")
    if not isinstance(pages_in, list) or not pages_in:
        raise ValidationError("the layout needs at least one page")
    if len(pages_in) > MAX_PAGES:
        raise ValidationError(f"at most {MAX_PAGES} pages")
    page_ids, widget_ids = set(), set()
    pages = [_clean_page(p, page_ids, widget_ids, i + 1) for i, p in enumerate(pages_in)]
    if all(p["hidden"] for p in pages):
        pages[0]["hidden"] = False
    return {"version": LAYOUT_VERSION, "settings": _clean_settings(layout.get("settings")), "pages": pages}


# --------------------------------------------------------------------------------------
# Templates and migration
# --------------------------------------------------------------------------------------
def page_from_template(template_id, page_id=None):
    tpl = templates().get(template_id)
    if tpl is None:
        raise ValidationError(f"unknown template: {template_id}")
    return {"id": page_id or tpl["id"], "title": tpl["title"], "icon": tpl["icon"], "hidden": False,
            "widgets": [dict(w, options=dict(w.get("options") or {})) for w in tpl["widgets"]]}


def default_layout():
    order = _read_json("templates.json")["default"]
    return validate({"pages": [page_from_template(t) for t in order]})


def migrate_from_v3(cfg):
    """The fixed tabs of v3 become the default pages; their clock theme and idle time carry over."""
    layout = default_layout()
    theme = cfg.get("clock_theme")
    for page in layout["pages"]:
        for widget in page["widgets"]:
            if widget["type"] == "clock" and theme in widget_types()["clock"]["options"][0]["values"]:
                widget["options"]["style"] = theme
    idle = cfg.get("idle_clock")
    if isinstance(idle, int) and not isinstance(idle, bool):
        layout["settings"]["home_timeout"] = max(0, min(3600, idle * 60))
    layout["migrated_from"] = 3
    return layout


# --------------------------------------------------------------------------------------
# Storage
# --------------------------------------------------------------------------------------
def layout_path():
    folder = config.DROP_DIR if os.path.isdir(config.DROP_DIR) else config.private_dir("panel")
    return os.path.join(folder, "layout.json")


def state_path():
    return os.path.join(config.private_dir("panel"), "widget_state.json")


def _write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def revision():
    return _revision["n"]


def on_change(callback):
    _listeners.append(callback)


def _bump():
    _revision["n"] += 1
    for callback in list(_listeners):
        try:
            callback(_revision["n"])
        except Exception as exc:  # a listener must never break a save
            print(f"[layout] listener failed: {exc}", flush=True)


def load_saved():
    """The saved layout; the default (migrated from v3 settings) when there is none or it is broken."""
    path = layout_path()
    with _lock:
        try:
            with open(path, encoding="utf-8") as fh:
                return validate(json.load(fh))
        except (OSError, ValueError):
            pass
        layout = migrate_from_v3(config.load_config())
        try:
            _write_json(path, layout)
        except OSError as exc:
            print(f"[layout] could not save the first layout: {exc}", flush=True)
        return layout


def current():
    """What the panel shows: a live preview from the PC editor while one is active, else the saved layout."""
    if _preview["layout"] is not None and time.time() < _preview["until"]:
        return dict(_preview["layout"], preview=True, preview_left=int(_preview["until"] - time.time()))
    return load_saved()


def save(layout):
    cleaned = validate(layout)
    with _lock:
        _write_json(layout_path(), cleaned)
        _preview.update(layout=None, until=0.0)
    _bump()
    return cleaned


def preview(layout, seconds=PREVIEW_SECONDS):
    cleaned = validate(layout)
    _preview.update(layout=cleaned, until=time.time() + max(10, min(1800, int(seconds))))
    _bump()
    return cleaned


def end_preview():
    had = _preview["layout"] is not None
    _preview.update(layout=None, until=0.0)
    if had:
        _bump()
    return had


def apply_template(template_id, page_id=None, replace=False):
    """Adds a template as a new page (or replaces the page with that id)."""
    layout = load_saved()
    page = page_from_template(template_id)
    ids = {p["id"] for p in layout["pages"]}
    if page_id and replace:
        layout["pages"] = [dict(page, id=page_id) if p["id"] == page_id else p for p in layout["pages"]]
    else:
        base, n = page["id"], 2
        while page["id"] in ids:
            page["id"] = f"{base}{n}"
            n += 1
        layout["pages"].append(page)
    return save(layout)


def reset():
    return save(default_layout())


def update_settings(changes):
    """Merges `changes` into the saved panel settings (theme, tool order...). Unknown keys are dropped."""
    if not isinstance(changes, dict):
        raise ValidationError("settings must be an object")
    layout = load_saved()
    merged = dict(layout["settings"])
    for key, value in changes.items():
        if key in SETTINGS_DEFAULTS:
            merged[key] = dict(merged[key], **value) if key == "night" and isinstance(value, dict) else value
    layout["settings"] = merged
    return save(layout)


PAGE_OPS = ("move", "hide", "show", "rename", "icon", "delete")


def edit_page(op, page_id, value=None):
    """One change to the page list from the tablet's page editor. Returns the saved layout."""
    if op not in PAGE_OPS:
        raise ValidationError(f"op must be one of {', '.join(PAGE_OPS)}")
    layout = load_saved()
    pages = layout["pages"]
    index = next((i for i, p in enumerate(pages) if p["id"] == page_id), None)
    if index is None:
        raise ValidationError("no such page")
    page = pages[index]
    if op == "move":
        if value not in (-1, 1):
            raise ValidationError("move by -1 or 1")
        other = index + value
        if 0 <= other < len(pages):
            pages[index], pages[other] = pages[other], pages[index]
    elif op in ("hide", "show"):
        if op == "hide" and sum(1 for p in pages if not p["hidden"]) <= 1 and not page["hidden"]:
            raise ValidationError("the last visible page cannot be hidden")
        page["hidden"] = op == "hide"
    elif op == "rename":
        title = _text(value, 40, "").strip()
        if not title:
            raise ValidationError("a page needs a name")
        page["title"] = title
    elif op == "icon":
        page["icon"] = _text(value, 8, "")
    elif op == "delete":
        if len(pages) <= 1:
            raise ValidationError("the last page cannot be deleted")
        del pages[index]
    return save(layout)


# --------------------------------------------------------------------------------------
# Per-widget state (note text, ticked items, counters): small and written from the tablet itself
# --------------------------------------------------------------------------------------
def load_state():
    try:
        with open(state_path(), encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def set_state(widget_id, value):
    if not isinstance(widget_id, str) or not STATE_ID_RE.match(widget_id):
        raise ValidationError("unknown widget")
    if len(json.dumps(value)) > MAX_STATE_BYTES:
        raise ValidationError("too much data for one widget")
    with _lock:
        data = load_state()
        known = {w["id"] for p in load_saved()["pages"] for w in p["widgets"]}
        # a stack keeps its inner widgets' state under "<stack id>-<type>"
        data = {k: v for k, v in data.items() if k in known or k.rsplit("-", 1)[0] in known}
        if value is None:
            data.pop(widget_id, None)
        else:
            data[widget_id] = value
        _write_json(state_path(), data)
    return data.get(widget_id)
