"""The v4 commands: tablet tool, layout, pair, push, shortcuts, rules.

`tablet tool` is the command-line face of the same tool registry the tablet's settings sheets and
status widgets use (android/server/panel/tools.json): PC-side tools are handled right here, tablet
tools go through the signed link (tool_list / tool_get / tool_set / tool_action).
"""

import json
import sys
import time

from . import config, link, pctools, rules

TRUE_WORDS = ("on", "true", "yes", "1")
FALSE_WORDS = ("off", "false", "no", "0")


class CliError(ValueError):
    pass


def _print_result(res):
    text = res.get("message") or ("Done." if res.get("success") else "Failed.")
    print(text, file=sys.stdout if res.get("success") else sys.stderr)
    report = (res.get("data") or {}).get("report") if isinstance(res.get("data"), dict) else None
    if report and report not in text:
        print(report)
    return 0 if res.get("success") else 1


def _remote(name, **args):
    return link.remote_action(name, **args)


# --------------------------------------------------------------------------------------------------
# tablet tool
# --------------------------------------------------------------------------------------------------
STATE_MARK = {"ok": "on ", "off": "off", "warn": "!  ", "error": "ERR"}


def parse_value(field, text):
    kind = field["type"]
    if kind == "bool":
        low = text.lower()
        if low in TRUE_WORDS:
            return True
        if low in FALSE_WORDS:
            return False
        raise CliError(f"{field['key']}: on or off")
    if kind == "int":
        try:
            return int(text)
        except ValueError:
            raise CliError(f"{field['key']}: a whole number")
    return text


def parse_pairs(pairs):
    out = {}
    for pair in pairs:
        if "=" not in pair:
            raise CliError(f"expected key=value, got {pair!r}")
        key, value = pair.split("=", 1)
        out[key.strip()] = value
    return out


def tool_list():
    rows = [(tool_id, "pc", st) for tool_id, st in pctools.all_status().items()]
    try:
        reply = _remote("tool_list")
        tablet_rows = [(t["id"], "tablet", t) for t in (reply.get("data") or {}).get("tools", []) if t.get("side") != "pc"]
        tablet_error = "" if reply.get("success") else reply.get("message", "")
    except Exception as exc:          # no tablet: still show the PC's tools
        tablet_rows, tablet_error = [], str(exc)
    for tool_id, side, st in rows + tablet_rows:
        print(f"  [{STATE_MARK.get(st.get('state'), '?  ')}] {tool_id:<14} {side:<6} {st.get('summary', '')}")
    sys.stdout.flush()
    if tablet_error:
        print(f"\nTablet tools not listed: {tablet_error}", file=sys.stderr)
    print("\nDetails and settings: tablet tool <id>   Change: tablet tool <id> set key=value   Run: tablet tool <id> <action>")
    return 0


def _describe(tool_id):
    if tool_id in pctools.pc_tools():
        return pctools.describe(tool_id)
    reply = _remote("tool_get", tool=tool_id)
    if not reply.get("success"):
        raise CliError(reply.get("message") or "unknown tool")
    return reply["data"]


def _show(desc):
    tool, values, st = desc["tool"], desc.get("values") or {}, desc.get("status") or {}
    print(f"{tool['title']} ({tool['id']}, {tool['side']})")
    print(f"  {STATE_MARK.get(st.get('state'), '?').strip()}: {st.get('summary', '')}")
    if st.get("error"):
        print(f"  error: {st['error']}")
    for label, value in st.get("metrics") or []:
        print(f"  {label}: {value}")
    if tool["fields"]:
        print("Settings:")
        for field in tool["fields"]:
            value = values.get(field["key"])
            if field["type"] == "secret":
                value = "(set)" if value else "(empty)"
            elif field["type"] == "bool":
                value = "on" if value else "off"
            extra = f"  [{'|'.join(field['values'])}]" if field["type"] == "select" else ""
            lock = "  (locked)" if field.get("locked") else ""
            print(f"  {field['key']:<18} = {value}{extra}{lock}   {field['label']}")
    if tool["actions"]:
        print("Actions:")
        for action in tool["actions"]:
            args = " ".join(f"{a['key']}=…" for a in action.get("args", []))
            print(f"  {action['id']:<14} {action['label']}{('   ' + args) if args else ''}")
    return 0


def tool_set(tool_id, pairs):
    desc = _describe(tool_id)
    fields = {f["key"]: f for f in desc["tool"]["fields"]}
    raw = parse_pairs(pairs)
    unknown = [k for k in raw if k not in fields]
    if unknown:
        raise CliError(f"{tool_id} has no setting {unknown[0]!r}; see: tablet tool {tool_id}")
    updates = {k: parse_value(fields[k], v) for k, v in raw.items()}
    if tool_id in pctools.pc_tools():
        reply = pctools.set_values(tool_id, updates)
    else:
        reply = _remote("tool_set", tool=tool_id, values=updates)
    return _print_result(reply)


def tool_action(tool_id, action_id, pairs, ask=input):
    desc = _describe(tool_id)
    action = next((a for a in desc["tool"]["actions"] if a["id"] == action_id), None)
    if action is None:
        raise CliError(f"{tool_id} has no action {action_id!r}; see: tablet tool {tool_id}")
    args = parse_pairs(pairs)
    for spec in action.get("args", []):
        if spec.get("required") and not args.get(spec["key"]):
            raise CliError(f"{action_id} needs {spec['key']}=…")
    if action.get("confirm") and sys.stdin.isatty():
        if not ask(f"{action['confirm']} [y/N] ").strip().lower().startswith("y"):
            print("Cancelled.")
            return 1
    if tool_id in pctools.pc_tools():
        ok, message, data = pctools.run_action(tool_id, action_id, args)
        return _print_result({"success": ok, "message": message, "data": data})
    return _print_result(_remote("tool_action", tool=tool_id, op=action_id, args=args))


def main_tool(args):
    """tablet tool [ID [set key=value ... | ACTION [key=value ...] | json]]"""
    try:
        if not args or args[0] == "list":
            return tool_list()
        tool_id, rest = args[0], args[1:]
        if not rest:
            return _show(_describe(tool_id))
        if rest[0] == "json":
            print(json.dumps(_describe(tool_id), indent=2, ensure_ascii=False))
            return 0
        if rest[0] == "set":
            if len(rest) < 2:
                raise CliError("usage: tablet tool <id> set key=value [key=value ...]")
            return tool_set(tool_id, rest[1:])
        return tool_action(tool_id, rest[0], rest[1:])
    except (CliError, pctools.ToolError) as exc:
        print(f"tablet tool: {exc}", file=sys.stderr)
        return 2


# --------------------------------------------------------------------------------------------------
# tablet layout
# --------------------------------------------------------------------------------------------------
def _read_layout(path):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise CliError(f"cannot read {path}: {exc}")
    return data.get("layout", data) if isinstance(data, dict) else data


def main_layout(args):
    """tablet layout [pages | export FILE | import FILE | preview FILE [SECONDS] | stop | template ID [PAGE] [--replace] | reset]"""
    op = args[0] if args else "pages"
    rest = args[1:]
    try:
        if op in ("pages", "show", "list"):
            reply = _remote("layout_get")
            if not reply.get("success"):
                return _print_result(reply)
            data = reply["data"]["layout"]
            for i, page in enumerate(data.get("pages", []), 1):
                kinds = ", ".join(w.get("type", "?") for w in page.get("widgets", []))
                title = (page.get("title") or "Page") + (" (hidden)" if page.get("hidden") else "")
                count = len(page.get("widgets", []))
                print(f"  {i:>2}. {title:<16} {count} widget{'' if count == 1 else 's'}: {kinds}")
            if reply["data"].get("preview"):
                print("A preview is showing on the tablet (tablet layout stop ends it).")
            return 0
        if op == "export":
            reply = _remote("layout_get")
            if not reply.get("success"):
                return _print_result(reply)
            text = json.dumps(reply["data"]["layout"], indent=2, ensure_ascii=False)
            if rest:
                with open(rest[0], "w", encoding="utf-8") as fh:
                    fh.write(text + "\n")
                print(f"Saved to {rest[0]}.")
            else:
                print(text)
            return 0
        if op == "import" and rest:
            return _print_result(_remote("layout_set", layout=_read_layout(rest[0])))
        if op == "preview" and rest:
            seconds = int(rest[1]) if len(rest) > 1 and rest[1].isdigit() else 60
            return _print_result(_remote("layout_preview", layout=_read_layout(rest[0]), seconds=seconds))
        if op == "stop":
            return _print_result(_remote("layout_preview", stop=True))
        if op == "template" and rest:
            replace = "--replace" in rest
            words = [w for w in rest if w != "--replace"]
            return _print_result(_remote("layout_template", template=words[0], page=words[1] if len(words) > 1 else None,
                                         replace=replace))
        if op == "reset":
            return _print_result(_remote("layout_template", reset=True))
    except CliError as exc:
        print(f"tablet layout: {exc}", file=sys.stderr)
        return 2
    print("usage: tablet layout [pages | export [FILE] | import FILE | preview FILE [SECONDS] | stop | "
          "template ID [PAGE] [--replace] | reset]", file=sys.stderr)
    return 2


# --------------------------------------------------------------------------------------------------
# tablet pair
# --------------------------------------------------------------------------------------------------
def main_pair(args, wait=True, sleep=time.sleep):
    """tablet pair [--minutes N] [--no-wait]: shows a 6-digit code to type on the tablet."""
    from . import agent, panel_auth, qr, service
    minutes = 5
    if "--minutes" in args:
        try:
            minutes = max(1, min(30, int(args[args.index("--minutes") + 1])))
        except (IndexError, ValueError):
            print("usage: tablet pair [--minutes N] [--no-wait]", file=sys.stderr)
            return 2
    wait = wait and "--no-wait" not in args
    if not service.agent_responding():
        print("The PC agent is not running, so the tablet cannot reach this PC. Start it: tablet service start",
              file=sys.stderr)
        return 1
    code, seconds = agent.start_pairing(minutes * 60)
    address = f"http://{service.lan_address()}:{agent.DEFAULT_PORT}"
    print(f"\n   Pairing code:  {code[:3]} {code[3:]}\n")
    print(f"On the tablet: Settings > Pairing & devices > Pair with the code (valid {minutes} min).")
    print(f"If the tablet does not find this PC, give it the address too: {address}")
    if sys.stdout.isatty():
        print()
        print(qr.terminal(f"mts-pair:{address}#{code}"))
    if not wait:
        return 0
    deadline = time.time() + seconds
    try:
        while time.time() < deadline:
            if agent.pairing_code() is None:
                check = panel_auth.fingerprint(config.token())[:6].upper()
                print(f"\nPaired. The tablet should show the check code {check}.")
                return 0
            sleep(1)
    except KeyboardInterrupt:
        agent.stop_pairing()
        print("\nPairing cancelled.")
        return 130
    agent.stop_pairing()
    print("\nThe code expired. Run tablet pair again.", file=sys.stderr)
    return 1


# --------------------------------------------------------------------------------------------------
# tablet push
# --------------------------------------------------------------------------------------------------
def main_push(args):
    """tablet push notify TITLE [MESSAGE] [--level L] | value KEY VALUE [--label L] | page NAME [SECONDS] | clear"""
    def option(name, default=None):
        if name in args:
            i = args.index(name)
            if i + 1 < len(args):
                value = args[i + 1]
                del args[i:i + 2]
                return value
        return default
    args = list(args)
    level = option("--level", "info")
    label = option("--label")
    kind = args[0] if args else ""
    if kind == "notify" and len(args) >= 2:
        return _print_result(_remote("panel_push", kind="notify", title=args[1], message=" ".join(args[2:]), level=level, source="pc"))
    if kind == "value" and len(args) >= 3:
        return _print_result(_remote("panel_push", kind="value", key=args[1], value=" ".join(args[2:]), label=label))
    if kind == "page" and len(args) >= 2:
        seconds = int(args[2]) if len(args) > 2 and args[2].isdigit() else 60
        return _print_result(_remote("panel_push", kind="show_page", page=args[1], seconds=seconds))
    if kind == "clear":
        return _print_result(_remote("panel_push", kind="clear"))
    print("usage: tablet push notify TITLE [MESSAGE] [--level info|ok|warn|error] | value KEY VALUE [--label L] | "
          "page NAME [SECONDS] | clear", file=sys.stderr)
    return 2


# --------------------------------------------------------------------------------------------------
# tablet rules
# --------------------------------------------------------------------------------------------------
def describe_rule(rule):
    when, then = rule["when"], rule["then"]
    cond = {"cpu_above": "CPU > {v}%", "ram_above": "RAM > {v}%", "gpu_above": "GPU > {v}%", "temp_above": "temperature > {v} °C",
            "battery_below": "PC battery < {v}%", "process_started": "{v} starts", "process_stopped": "{v} stops",
            "time": "at {v}", "music_playing": "music plays", "music_stopped": "music stops",
            "app_in_front": "{v} is in front", "mic_in_use": "the microphone is in use",
            "camera_in_use": "the camera is in use"}[when["kind"]].format(v=when["value"] if not isinstance(when["value"], float) else "%g" % when["value"])
    if when.get("for"):
        cond += f" for {when['for']} s"
    act = {"notify": lambda: f"notify \"{then['title']}\"", "value": lambda: f"set value {then['key']}",
           "show_page": lambda: f"show page {then['page']}"}[then["kind"]]()
    return f"when {cond}: {act}"


def hook_url(hook):
    from . import agent, service
    return f"http://{service.lan_address()}:{agent.DEFAULT_PORT}/hook/{hook['id']}/{hook['secret']}"


def main_rules(args):
    """tablet rules [list | on | off | remove ID | add-notify NAME CONDITION VALUE TITLE | hook NAME]"""
    op = args[0] if args else "list"
    try:
        if op == "list":
            data = rules.load()
            print(f"Rules are {'on' if data['enabled'] else 'paused'}.")
            for rule in data["rules"]:
                print(f"  {rule['id']:>4} {'on ' if rule.get('enabled', True) else 'off'} {rule['name']:<18} {describe_rule(rule)}")
            for hook in data["hooks"]:
                print(f"  {hook['id']:>4} hook {hook['name']:<17} POST {hook_url(hook)}")
            if not data["rules"] and not data["hooks"]:
                print("  None yet. Make them in the PC app (Rules), or: tablet rules add-notify \"Hot CPU\" temp_above 85 \"CPU is hot\"")
            return 0
        if op in ("on", "off"):
            rules.set_enabled(op == "on")
            print(f"Rules {'on' if op == 'on' else 'paused'}.")
            return 0
        if op == "remove" and len(args) == 2:
            rules.remove(args[1])
            print("Removed.")
            return 0
        if op == "add-notify" and len(args) >= 5:
            rule = rules.add_rule({"name": args[1], "when": {"kind": args[2], "value": args[3]},
                                   "then": {"kind": "notify", "title": args[4], "message": " ".join(args[5:])}})
            print(f"Added {rule['id']}: {describe_rule(rule)}")
            return 0
        if op == "hook" and len(args) >= 2:
            hook = rules.add_hook({"name": args[1], "then": {"kind": "notify", "title": args[1]}})
            print(f"Added {hook['id']}. Call it from anything on your network:")
            print(f"  curl -X POST -H 'Content-Type: application/json' -d '{{\"message\": \"Build done\"}}' {hook_url(hook)}")
            return 0
    except rules.RuleError as exc:
        print(f"tablet rules: {exc}", file=sys.stderr)
        return 2
    print("usage: tablet rules [list | on | off | remove ID | add-notify NAME CONDITION VALUE TITLE [MESSAGE] | hook NAME]\n"
          f"conditions: {', '.join(rules.CONDITIONS)}\n"
          f"({', '.join(rules.NO_VALUE)} take no value: write - for it)", file=sys.stderr)
    return 2


def main_shortcuts(args):
    from . import pcshortcuts
    return pcshortcuts.main_shortcuts(args)
