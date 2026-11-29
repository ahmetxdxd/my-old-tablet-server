"""Shortcut buttons for the tablet: each one runs a command, opens an address or sends a key combination on the PC.

They are made in the PC app (or `tablet shortcuts add`) and only ever run by id: the tablet asks for
"shortcut s3", never for a command line, so a stolen pairing token cannot run anything new.
Commands run without a shell (argument list), detached, with the user's own rights.

Stored in ~/.config/my-tablet-server/shortcuts.json:
  {"shortcuts": [{"id": "s1", "name": "Terminal", "icon": "💲", "group": "Apps", "kind": "command", "target": "konsole"}]}
"""

import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import webbrowser

from . import config

FILE = "shortcuts.json"
KINDS = ("command", "url", "keys", "macro")
MAX_SHORTCUTS = 60
ID_RE = re.compile(r"^s\d{1,6}$")
URL_RE = re.compile(r"^(https?|steam|spotify|obsidian|vscode)://[^\s\"'<>`]{1,500}$")
KEYS_RE = re.compile(r"^[A-Za-z0-9+_ ]{1,60}$")
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
MACRO_STEPS = 20
MACRO_WAIT_MS = 15000          # all waits of one macro together
IS_WINDOWS = os.name == "nt"


class ShortcutError(ValueError):
    pass


def load():
    data = config.load_json(FILE, {"shortcuts": []})
    items = data.get("shortcuts") if isinstance(data, dict) else None
    return [s for s in items or [] if isinstance(s, dict) and ID_RE.match(str(s.get("id", "")))]


def save(items):
    config.save_json(FILE, {"shortcuts": items[:MAX_SHORTCUTS]})


def public_list():
    """What the tablet sees: no command lines."""
    return [{"id": s["id"], "name": s.get("name", ""), "icon": s.get("icon", ""), "group": s.get("group", ""),
             "kind": s.get("kind", "command"), "color": s.get("color", ""), "confirm": bool(s.get("confirm"))}
            for s in load()]


def parse_macro(text):
    """A macro is one step per line: `keys ctrl+c`, `url https://...`, `command konsole`, `wait 500` (ms).
    -> [(kind, argument), ...]; raises ShortcutError naming the line that is wrong."""
    steps, total_wait = [], 0
    for number, line in enumerate(str(text or "").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        word, _, arg = line.partition(" ")
        word, arg = word.lower(), arg.strip()
        if word == "wait":
            if not arg.isdigit() or not 0 < int(arg) <= MACRO_WAIT_MS:
                raise ShortcutError(f"line {number}: wait takes milliseconds, like wait 500")
            total_wait += int(arg)
        elif word in ("keys", "url", "command"):
            _check_target(word, arg, f"line {number}: ")
        else:
            raise ShortcutError(f"line {number}: start with keys, url, command or wait")
        steps.append((word, arg))
    if not steps:
        raise ShortcutError("a macro needs at least one step, one per line")
    if len(steps) > MACRO_STEPS:
        raise ShortcutError(f"at most {MACRO_STEPS} steps in a macro")
    if total_wait > MACRO_WAIT_MS:
        raise ShortcutError(f"the waits add up to more than {MACRO_WAIT_MS // 1000} seconds")
    return steps


def _check_target(kind, target, where=""):
    if kind == "command":
        try:
            argv = shlex.split(target, posix=not IS_WINDOWS)
        except ValueError as exc:
            raise ShortcutError(f"{where}the command cannot be read: {exc}")
        if not argv or len(target) > 1000:
            raise ShortcutError(f"{where}type the command to run")
    elif kind == "url" and not URL_RE.match(target):
        raise ShortcutError(f"{where}an address starts with http:// or https:// (or steam://, spotify://)")
    elif kind == "keys" and not KEYS_RE.match(target):
        raise ShortcutError(f"{where}keys look like ctrl+alt+t")


def clean(entry):
    if not isinstance(entry, dict):
        raise ShortcutError("a shortcut is an object")
    name = re.sub(r"[\x00-\x1f\x7f]", "", str(entry.get("name") or "")).strip()[:40]
    if not name:
        raise ShortcutError("give the shortcut a name")
    kind = entry.get("kind") or "command"
    if kind not in KINDS:
        raise ShortcutError("kind is command, url, keys or macro")
    target = str(entry.get("target") or "").strip()
    if kind == "macro":
        if len(target) > 4000:
            raise ShortcutError("the macro is too long")
        parse_macro(target)
        target = "\n".join(line.strip() for line in target.splitlines() if line.strip())
    else:
        _check_target(kind, target)
    icon = str(entry.get("icon") or "")[:4]
    group = re.sub(r"[\x00-\x1f\x7f]", "", str(entry.get("group") or "")).strip()[:24]
    color = str(entry.get("color") or "").strip()
    if color and not COLOR_RE.match(color):
        raise ShortcutError("the colour looks like #2dd4bf")
    return {"name": name, "icon": icon, "group": group, "kind": kind, "target": target,
            "color": color.lower(), "confirm": entry.get("confirm") is True}


def add(entry):
    items = load()
    if len(items) >= MAX_SHORTCUTS:
        raise ShortcutError(f"at most {MAX_SHORTCUTS} shortcuts")
    numbers = [int(s["id"][1:]) for s in items]
    item = dict(clean(entry), id="s%d" % (max(numbers, default=0) + 1))
    items.append(item)
    save(items)
    return item


def update(shortcut_id, entry):
    items = load()
    for i, s in enumerate(items):
        if s["id"] == shortcut_id:
            items[i] = dict(clean(entry), id=shortcut_id)
            save(items)
            return items[i]
    raise ShortcutError("no such shortcut")


def remove(shortcut_id):
    items = load()
    kept = [s for s in items if s["id"] != shortcut_id]
    if len(kept) == len(items):
        raise ShortcutError("no such shortcut")
    save(kept)


def move(shortcut_id, step):
    items = load()
    index = next((i for i, s in enumerate(items) if s["id"] == shortcut_id), None)
    if index is None:
        raise ShortcutError("no such shortcut")
    other = max(0, min(len(items) - 1, index + (1 if step > 0 else -1)))
    items[index], items[other] = items[other], items[index]
    save(items)


# --------------------------------------------------------------------------------------------------
def _spawn(argv):
    kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if IS_WINDOWS:
        kwargs["creationflags"] = 0x00000008 | 0x00000200      # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(argv, **kwargs)      # noqa: S603 - argument list chosen by the PC's user, no shell


def _send_keys(combo):
    keys = [k.strip().lower() for k in combo.replace(" ", "+").split("+") if k.strip()]
    if IS_WINDOWS:
        from . import winsys
        return winsys.send_keys(keys)
    if shutil.which("xdotool") and not os.environ.get("WAYLAND_DISPLAY"):
        _spawn(["xdotool", "key", "+".join(keys)])
        return True, "Keys sent."
    if shutil.which("ydotool"):
        return False, "Key shortcuts on Wayland need ydotool key codes; use a command shortcut instead."
    return False, "Sending keys needs xdotool (X11) on this PC."


def run(shortcut_id, sleep=time.sleep, background=True):
    """Returns (ok, message)."""
    item = next((s for s in load() if s["id"] == shortcut_id), None)
    if item is None:
        return False, "That shortcut no longer exists on the PC."
    if item.get("kind") == "macro":
        try:
            steps = parse_macro(item["target"])
        except ShortcutError as exc:
            return False, f"{item['name']}: {exc}"
        if background:
            threading.Thread(target=_run_steps, args=(steps, sleep), daemon=True).start()
            return True, f"Running {item['name']} ({len(steps)} steps)."
        return _run_steps(steps, sleep)
    return _run_one(item["name"], item.get("kind", "command"), item["target"])


def _run_steps(steps, sleep):
    for kind, arg in steps:
        if kind == "wait":
            sleep(int(arg) / 1000)
            continue
        ok, message = _run_one(kind, kind, arg)
        if not ok:
            return False, message
    return True, "Macro done."


def _run_one(name, kind, target):
    item = {"name": name}
    try:
        if kind == "url":
            if IS_WINDOWS:
                os.startfile(target)        # noqa: S606 - validated address
            elif shutil.which("xdg-open"):
                _spawn(["xdg-open", target])
            else:
                webbrowser.open(target)
            return True, f"Opened {item['name']}."
        if kind == "keys":
            return _send_keys(target)
        argv = shlex.split(target, posix=not IS_WINDOWS)
        if not (shutil.which(argv[0]) or os.path.isfile(argv[0])):
            return False, f"{argv[0]} was not found on the PC."
        _spawn(argv)
        return True, f"Started {item['name']}."
    except OSError as exc:
        return False, f"{item['name']}: {exc}"


def main_shortcuts(args):
    """`tablet shortcuts [list | add NAME KIND TARGET [ICON] | remove ID | run ID]`"""
    op = args[0] if args else "list"
    try:
        if op == "list":
            for s in load():
                print(f"{s['id']:>5}  {s.get('icon', ''):2} {s['name']:<24} {s.get('kind', 'command'):<8} {s['target'].replace(chr(10), ' ; ')}")
            if not load():
                print("No shortcuts yet. Add one: tablet shortcuts add \"Terminal\" command konsole")
            return 0
        if op == "add" and len(args) >= 4:
            target = args[3].replace(" ; ", "\n") if args[2] == "macro" else args[3]      # macro steps: "keys ctrl+c ; wait 300 ; ..."
            item = add({"name": args[1], "kind": args[2], "target": target, "icon": args[4] if len(args) > 4 else ""})
            print(f"Added {item['id']}: {item['name']}")
            return 0
        if op == "remove" and len(args) == 2:
            remove(args[1])
            print("Removed.")
            return 0
        if op == "run" and len(args) == 2:
            ok, message = run(args[1])
            print(message)
            return 0 if ok else 1
    except ShortcutError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print("usage: tablet shortcuts [list | add NAME command|url|keys TARGET [ICON] | remove ID | run ID]", file=sys.stderr)
    return 2
