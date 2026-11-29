"""Command line: ONE command table drives dispatch, `tablet help` and `tablet menu`.

The old command names (tablet-doctor, stereo-speakers, server-mode, ...) are kept as aliases so
habits survive. Anything that is not a known command is run in the tablet's Linux (as before).
"""

import argparse
import shlex
import sys
from collections import namedtuple

from . import __version__
from . import actions, adb as adb_mod, compat, config, debloat, devices, doctor, link, screen, service, speakers, store, terminal, wifi

Command = namedtuple("Command", "name aliases group summary usage handler")


class UsageError(Exception):
    pass


def ask_yes_no(question, default):
    if not sys.stdin.isatty():
        return default
    answer = input(f"{question} [{'Y/n' if default else 'y/N'}] ").strip().lower()
    return default if not answer else answer.startswith("y")


def say_result(res):
    text = res.get("message") or ("Done." if res.get("success") else "Failed.")
    print(text, file=sys.stdout if res.get("success") else sys.stderr)
    return 0 if res.get("success") else 1


def remote(name, body=None):
    return say_result(actions.run_tablet_action(name, body or {}))


def words(rest, what):
    text = " ".join(rest).strip()
    if not text:
        raise UsageError(f"{what} is required")
    return text


# --- handlers (each takes the list of arguments after the command name) ----------------------------------
def h_devices(rest):
    return devices.main_devices(rest)


def h_doctor(rest):
    return doctor.main_doctor(rest)


def h_terminal(rest):
    return terminal.open_console(manual_ip=rest[0] if rest and config.IP_RE.match(rest[0]) else None)


def h_linux(rest):
    from . import linuxenv
    return linuxenv.main(rest)


def h_run(rest):
    if not rest:
        raise UsageError("Usage: tablet run <command ...>   (runs inside the tablet's Linux: tablet linux install)")
    return terminal.run_in_linux(rest)


def h_ui(rest):
    from .ui import server
    return server.main_ui(rest)


def h_menu(rest):
    return menu()


def h_status(rest):
    return remote("status_text")


def h_store(rest):
    parser = argparse.ArgumentParser(prog="tablet store", add_help=False)
    parser.add_argument("action", nargs="?", default="list")
    parser.add_argument("item", nargs="*")
    args = parser.parse_args(rest)
    adb = adb_mod.Adb()
    if args.action == "search":
        if not args.item:
            raise UsageError("Usage: tablet store search <words>")
        serial = adb_mod.resolve_serial(adb, config.selected_device())
        sdk, abis = store.device_profile(adb, serial)
        print(store.format_search(store.search(" ".join(args.item), sdk, abis, say=print)))
        return 0
    if args.action in ("list", "json"):
        serial, packages, on_tablet = None, None, None
        try:
            lk = link.current(adb=adb)
            serial = lk.serial
            packages = adb.packages(serial) if serial else None
            reply = lk.action("store_list")
            if reply.get("success"):
                on_tablet = {i["id"]: i.get("installed") for i in (reply.get("data") or {}).get("items", [])}
        except link.LinkError:
            pass
        items = store.listing(packages, on_tablet)
        if args.action == "json":
            import json
            print(json.dumps({"device": serial, "items": items}))
        else:
            print(store.format_listing(items, serial))
        return 0
    if args.action == "sync":
        lk_serial = adb_mod.resolve_serial(adb, config.selected_device())
        if not lk_serial:
            raise UsageError("Copying apps needs the tablet attached over USB.")
        copied = store.sync_apps(adb, lk_serial)
        print(f"Copied {copied} apps; the tablet's store installs them without internet." if copied
              else "The tablet already has every app this checkout can give it.")
        return 0
    if args.action == "install" and args.item:
        lk = link.current(adb=adb)
        for item_id in args.item:
            print(store.install(item_id, adb, lk.serial, lk))
        return 0
    raise UsageError("Usage: tablet store [list|json|sync] | search <words> | install <id|fdroid:package>...")


def h_retro(rest):
    if not rest:
        raise UsageError("Usage: tablet game <" + "|".join(actions.GAMES) + ">")
    game = actions.v_choice(rest[0], actions.GAMES, name="game")
    adb = adb_mod.Adb()
    lk = link.current(adb=adb)
    if not lk.serial:
        raise UsageError("Installing a game needs the tablet attached over USB.")
    print(store.install_and_launch(adb, lk.serial, game))
    return 0


def h_panel(rest):
    action = rest[0] if rest else "status"
    if action in ("install", "update"):
        return h_update([])
    if action == "pair":
        lk = link.current()
        url = f"http://{devices.local_address(lk.ip or '1.1.1.1')}:5056"
        return say_result(lk.action("pair", pc_url=url, token=config.token()))
    if action == "open":
        return remote("open_panel")
    if action == "status":
        return remote("status_text")
    if action == "logs":
        return say_result(link.remote_action("logs"))
    if action == "sync-clock":
        from . import installer
        return say_result(link.remote_action("set_clock", epoch=int(__import__("time").time()), zone=installer.host_zone()))
    if action == "hermes":
        return h_store(["install", "hermes"])
    if action == "uninstall":
        return h_uninstall([])
    if action in ("restart", "stop"):
        raise UsageError("The app keeps its server running by itself; use: tablet doctor --fix to restart it.")
    raise UsageError("Usage: tablet panel install|pair|open|status|logs|sync-clock|hermes|uninstall")


def h_pc_agent(rest):
    return service.main_pc_agent(rest)


def h_battery_guard(rest):
    return service.main_battery_guard(rest)


def h_second_screen(rest):
    return screen.main_screen(rest)


def h_speakers(rest):
    return speakers.main_speakers(rest)


def h_screensaver(rest):
    first = rest[0] if rest else "art"
    if first == "stop":
        return remote("screensaver_stop")
    if first in actions.SCREENSAVER_OPTIONS:
        return remote("screensaver_option", {"name": first, "value": rest[1] if len(rest) > 1 else ""})
    if first.startswith("/"):
        return say_result(link.remote_action("screensaver", path=actions.v_remote_path(first)))
    return remote("screensaver", {"kind": first})


def h_radio(rest):
    first = rest[0] if rest else "lofi"
    if first == "list":
        print("Presets: " + ", ".join(g for g in actions.RADIO_GENRES if g != "stop") + "  (or any http(s) stream address; radio stop)")
        return 0
    if first == "off":
        first = "stop"
    return remote("radio", {"url": first} if first.startswith("http") else {"genre": first})


def h_yt(rest):
    return remote("yt_stop") if rest == ["stop"] else remote("yt", {"query": words(rest, "A song name or link")})


def h_watch(rest):
    return remote("watch_stop") if rest == ["stop"] else remote("watch", {"query": words(rest, "A video link or search")})


def h_alarm(rest):
    action = rest[0] if rest else "play"
    if action in ("stop", "off"):
        return remote("alarm_stop")
    if action == "list":
        return remote("alarm_list")
    return remote("alarm_play", {"name": rest[1] if action == "play" and len(rest) > 1 else (action if action != "play" else "")})


def h_cctv(rest):
    op = rest[0] if rest else "status"
    body = {"op": op}
    if op == "start":
        body.update(max_gb=rest[1] if len(rest) > 1 else None, seg_min=rest[2] if len(rest) > 2 else None)
    return remote("cctv", body)


def h_anime(rest):
    what = rest[0] if rest else "app"
    if what == "help":
        print("tablet anime [app|web|play <link or search>|stop]")
        return 0
    body = {"what": what}
    if len(rest) > 1:
        body["arg"] = " ".join(rest[1:])
    return remote("anime", body)


def h_mode(rest):
    mode = rest[0] if rest else "status"
    return remote("status_text") if mode == "status" else remote("mode", {"mode": mode})


def h_screen(rest):
    action = rest[0] if rest else "status"
    if action == "on":
        return remote("screen_on", {"level": rest[1]} if len(rest) > 1 else {})
    if action == "off":
        return remote("screen_off")
    if action in ("brightness", "set"):
        if len(rest) < 2:
            raise UsageError("Usage: tablet screen brightness <0-255>")
        return remote("brightness", {"level": rest[1]})
    return remote("status_text")


def h_volume(rest):
    if not rest:
        raise UsageError("Usage: tablet volume <0-100>")
    return remote("volume", {"level": rest[0]})


def h_play(rest):
    if rest == ["stop"]:
        return remote("sound_stop")
    return remote("play_sound", {"path": words(rest, "A sound file path on the tablet")})


def _debloat_saved():
    """The Debloat tool's settings saved on the tablet ({} when the tablet is not reachable)."""
    try:
        reply = link.remote_action("tool_get", tool="debloat")
        return ((reply.get("data") or {}).get("values") or {}) if reply.get("success") else {}
    except Exception:
        return {}


def _debloat_keep(saved=None):
    """The Debloat tool's 'never freeze' list."""
    text = (saved if saved is not None else _debloat_saved()).get("keep", "")
    return {line.strip() for line in str(text).splitlines() if line.strip()}


def _panel_is_home():
    try:
        reply = link.remote_action("home_app", op="status")
        return bool((reply.get("data") or {}).get("default")) if reply.get("success") else False
    except Exception:
        return False


def h_debloat(rest):
    parser = argparse.ArgumentParser(prog="tablet debloat", description="Freeze unused preinstalled apps and speed the tablet up.")
    parser.add_argument("op", nargs="?", default="apply", choices=("apply", "restore", "status", "speed", "groups"))
    parser.add_argument("-y", action="store_true", help="do not ask")
    parser.add_argument("--groups", help="comma-separated groups to freeze (see: tablet debloat groups); default: "
                                         "what the tablet's Debloat tool has chosen")
    parser.add_argument("--animations", choices=sorted(debloat.ANIMATIONS), help="animation speed")
    parser.add_argument("--screen-timeout", choices=list(debloat.TIMEOUTS), help="screen turns off after")
    args = parser.parse_args(rest)
    if args.op == "groups":
        for g in debloat.groups():
            print(f" {g['id']:11} {'on ' if g['default'] else 'off'} {len(g['packages']):3} apps  {g['title']}")
        return 0
    adb = adb_mod.Adb()
    try:
        serial = adb_mod.resolve_serial(adb, config.selected_device())
    except adb_mod.AdbError:
        serial = None
    rooted = bool(serial) and adb.has_root(serial)
    if args.op == "status":
        if not serial:
            raise UsageError("Connect the tablet over USB to see what is frozen.")
        names = debloat.frozen(adb, serial)
        print(f"{len(names)} of the listed apps are frozen." + (" " + ", ".join(names) if names else ""))
        return 0
    saved = _debloat_saved()
    options = dict(saved)
    if args.groups is not None:
        known = {g["id"] for g in debloat.groups()}
        chosen = [g.strip() for g in args.groups.split(",") if g.strip()]
        unknown = [g for g in chosen if g not in known]
        if unknown:
            raise UsageError(f"Unknown group: {', '.join(unknown)}. See: tablet debloat groups")
        options["groups"] = chosen
    if args.animations:
        options["animations"] = args.animations
    if args.screen_timeout:
        options["screen_timeout"] = args.screen_timeout
    options = debloat.clean_options(options)
    question = {"restore": "Re-enable every app the debloater froze?",
                "speed": f"Apply the speed settings (animations {options['animations']})?",
                "apply": f"Freeze the apps of {len(options['groups'])} groups ({', '.join(options['groups']) or 'none'}) "
                         f"and set animations to {options['animations']}?"}[args.op]
    if not args.y and not ask_yes_no(question, False):
        print("Nothing changed.")
        return 0
    if rooted or not serial:          # the tablet's own debloater (root), also over Wi-Fi
        if args.groups is not None or args.animations or args.screen_timeout:
            remote("tool_set", {"tool": "debloat", "values": {k: options[k] for k in ("groups", "animations", "screen_timeout")}})
        return remote("debloat", {"op": args.op})
    if args.op == "restore":
        print(debloat.restore(adb, serial))
    elif args.op == "speed":
        print(debloat.speed(adb, serial, options))
    else:
        print(debloat.apply(adb, serial, keep=_debloat_keep(saved), options=options,
                            home="launcher" in options["groups"] and _panel_is_home()))
    return 0


def install_parser(prog):
    parser = argparse.ArgumentParser(prog=prog, add_help=True)
    parser.add_argument("-y", "--yes", "--quick", "--fast", "-f", dest="yes", action="store_true",
                        help="answer yes to every question (never wipes an existing Linux system without --force)")
    parser.add_argument("--force", action="store_true", help="allow wiping an existing /data/local/linux")
    parser.add_argument("--no-linux", action="store_true", help="skip the Linux server component")
    parser.add_argument("--linux", action="store_true", help="install the Linux server component without asking")
    parser.add_argument("--no-hermes", action="store_true", help="do not copy Hermes Agent")
    parser.add_argument("--with-apps", action="store_true",
                        help="also leave copies of the store's apps on the tablet for offline installs (off by default:"
                             " apps are fetched when someone installs them)")
    parser.add_argument("--no-debloat", action="store_true", help="do not freeze bloatware")
    parser.add_argument("--debloat", action="store_true", help="freeze bloatware without asking")
    parser.add_argument("--no-open", action="store_true", help="do not open the panel on the tablet")
    return parser


def run_install(rest, update):
    from . import installer
    args = install_parser("tablet update" if update else "tablet install").parse_args(rest)
    opts = installer.InstallOptions(
        update=update, yes=args.yes, force=args.force, hermes=not args.no_hermes, apps=args.with_apps,
        open_panel=not args.no_open,
        linux=False if args.no_linux else (True if args.linux else None),
        debloat=False if args.no_debloat else (True if args.debloat else None), serial=config.selected_device())
    inst = installer.Installer(ask=ask_yes_no)
    plan = inst.plan(opts)
    for note in plan.notes:
        print("Note: " + note)
    print(f"{'Updating' if update else 'Installing on'} {plan.model} ({plan.serial}); copying: {', '.join(plan.payloads)}")
    for line in inst.execute(plan):
        print(line)
    return 0


def h_install(rest):
    return run_install(rest, update=False)


def h_update(rest):
    return run_install(rest, update=True)


def h_uninstall(rest):
    from . import installer
    if "-y" not in rest and "--yes" not in rest:
        print("This removes the app and its settings (including AI keys) from the tablet, deletes the Linux system "
              "in /data/local/linux if there is one, and removes the PC service and shortcuts.")
        if not ask_yes_no("Continue?", False):
            print("Cancelled. Nothing was changed.")
            return 0
    cleaned, lines = installer.Uninstaller(service_module=service).run(config.selected_device(), "--keep-config" in rest)
    print("\n".join(lines))
    return 0 if cleaned else 1


def h_shortcut(rest):
    from . import shortcuts
    if rest and rest[0] in ("remove", "uninstall"):
        removed = shortcuts.remove()
        print("Removed: " + (", ".join(removed) or "nothing to remove"))
    else:
        print("Created: " + ", ".join(shortcuts.install()))
    return 0


def h_forget_host(rest):
    if not rest:
        raise UsageError("Usage: tablet forget-host <ip>")
    return terminal.forget_host(rest[0])


def h_service(rest):
    return service.main_service(rest)


def h_wifi(rest):
    return wifi.main_wifi(rest)


def h_tool(rest):
    from . import toolcli
    return toolcli.main_tool(rest)


def h_layout(rest):
    from . import toolcli
    return toolcli.main_layout(rest)


def h_pair(rest):
    from . import toolcli
    return toolcli.main_pair(rest)


def h_setup(rest):
    from . import wizard
    return wizard.main_setup(rest)


def h_push(rest):
    from . import toolcli
    return toolcli.main_push(rest)


def h_shortcuts(rest):
    from . import toolcli
    return toolcli.main_shortcuts(rest)


def h_rules(rest):
    from . import toolcli
    return toolcli.main_rules(rest)


def h_help(rest):
    print(help_text())
    return 0


def h_version(rest):
    print(f"My Tablet Server {__version__}")
    return 0


# --- the ONE command table ------------------------------------------------------------------------------------
G_TABLET, G_LINK, G_MANAGE, G_SETUP = "Tablet", "PC and tablet together", "Manage", "Setup"
COMMANDS = [
    Command("status", ("server-status", "info"), G_TABLET, "Battery, memory, temperature, mode", "status", h_status),
    Command("screen", ("screen-ctrl",), G_TABLET, "Screen on/off and brightness", "screen on [0-255] | off | brightness <0-255>", h_screen),
    Command("volume", ("set-volume",), G_TABLET, "Speaker volume", "volume <0-100>", h_volume),
    Command("mode", ("server-mode", "my-tablet-server"), G_TABLET, "Server / Android / hybrid mode", "mode linux|android|hybrid|status", h_mode),
    Command("screensaver", ("ambient",), G_TABLET, "Screensaver videos and overlay", "screensaver art|aquarium|fireplace|matrix|dvd|stop | clock|battery on|off", h_screensaver),
    Command("radio", (), G_TABLET, "Internet radio", "radio lofi|jazz|classic|chill|rock|<url>|stop|list", h_radio),
    Command("yt", (), G_TABLET, "YouTube audio on the tablet", "yt <song or link> | yt stop", h_yt),
    Command("watch", (), G_TABLET, "Video on the tablet screen", "watch <link or search> | watch stop", h_watch),
    Command("play", ("play-sound",), G_TABLET, "Play a sound file on the tablet", "play <path on tablet> | play stop", h_play),
    Command("alarm", (), G_TABLET, "Wake-up alarm", "alarm play [name] | stop | list", h_alarm),
    Command("anime", (), G_TABLET, "Your own anime site or app, or play a link", "anime app|web|play <x>|stop", h_anime),
    Command("cctv", ("security-camera",), G_TABLET, "Security camera recorder", "cctv start [max_gb] [segment_min] | stop | status | list | clean | logs", h_cctv),
    Command("game", ("retro", "retro-store"), G_TABLET, "Install and start a game", "game " + "|".join(actions.GAMES), h_retro),
    Command("debloat", ("debloat-tablet", "optimize"), G_TABLET, "Freeze bloatware, speed up", "debloat [apply|speed|restore|status|groups] [--groups a,b] [--animations off|fast|normal] [-y]", h_debloat),
    Command("second-screen", ("second_screen", "screen-share"), G_LINK, "Use the tablet as a second monitor", "second-screen start|usb|wifi [left|right|top|bottom] [--size WxH] | stop | status", h_second_screen),
    Command("speakers", ("stereo-speakers", "stereo", "audio-stream-pc"), G_LINK, "PC audio on the tablet speakers", "speakers start [--snapcast] [--cava] [--tablet ID] [--channel ID=left|right|both] | stop | status | cava", h_speakers),
    Command("terminal", ("term", "ssh", "console", "shell", "connect", "tablet-terminal", "tablet-term", "tablet-ssh"), G_LINK, "The tablet's Linux console", "terminal [ip]", h_terminal),
    Command("run", ("exec", "tablet-cmd"), G_LINK, "Run a command in the tablet's Linux", "run <command ...>", h_run),
    Command("linux", ("alpine", "userland"), G_LINK, "Alpine Linux on the tablet (no root needed)", "linux [status|install|start|stop|key|remove] [-y]", h_linux),
    Command("tool", ("tools",), G_LINK, "Every tool: status, settings, actions", "tool [ID [set key=value ... | ACTION [key=value ...] | json]]", h_tool),
    Command("layout", ("pages",), G_LINK, "The tablet panel's pages", "layout [pages | export [FILE] | import FILE | preview FILE [SECONDS] | stop | template ID [PAGE] [--replace] | reset]", h_layout),
    Command("pair", (), G_LINK, "Pair a tablet with a 6-digit code", "pair [--minutes N] [--no-wait]", h_pair),
    Command("push", ("notify",), G_LINK, "Show something on the tablet panel", "push notify TITLE [MESSAGE] [--level L] | value KEY VALUE [--label L] | page NAME [SECONDS] | clear", h_push),
    Command("shortcuts", (), G_LINK, "Buttons on the tablet that act on this PC", "shortcuts [list | add NAME command|url|keys|macro TARGET [ICON] | remove ID | run ID]  (macro: \"keys ctrl+c ; wait 300 ; url https://...\")", h_shortcuts),
    Command("rules", ("webhooks",), G_LINK, "PC events shown on the tablet", "rules [list | on | off | remove ID | add-notify NAME CONDITION VALUE TITLE | hook NAME]", h_rules),
    Command("wifi", ("sync-wifi",), G_LINK, "Copy this PC's Wi-Fi to the tablet", "wifi sync", h_wifi),
    Command("devices", ("devs", "list", "tablet-devices"), G_MANAGE, "List, select, add, scan tablets", "devices [json|set-active <id>|connect <ip>|scan]", h_devices),
    Command("doctor", ("check", "diag", "diagnose", "tablet-doctor"), G_MANAGE, "Health checks and repairs", "doctor [--fix] [--json]", h_doctor),
    Command("store", ("tablet-store", "auto-downloader"), G_MANAGE, "Apps and components", "store [list|sync] | search <words> | install <id|fdroid:pkg>", h_store),
    Command("install", ("rootless", "tablet-rootless"), G_MANAGE, "Set up a tablet (rooted or not)", "install [-y] [--force] [--no-linux] [--no-hermes] [--no-debloat]", h_install),
    Command("update", ("upgrade",), G_MANAGE, "Update the tablet app, nothing wiped", "update", h_update),
    Command("uninstall", ("remove", "revert"), G_MANAGE, "Remove everything from tablet and PC", "uninstall [-y]", h_uninstall),
    Command("panel", ("tablet-panel",), G_MANAGE, "Tablet panel: pair, open, logs", "panel pair|open|status|logs|sync-clock|hermes", h_panel),
    Command("setup", ("wizard", "first-run"), G_SETUP, "Step-by-step first setup", "setup", h_setup),
    Command("ui", ("gui", "dashboard", "web", "tablet-dashboard"), G_SETUP, "Open the desktop dashboard", "ui [--no-open]", h_ui),
    Command("service", ("tablet-daemon",), G_SETUP, "The PC background service", "service install|uninstall|status|start|stop|run", h_service),
    Command("pc-agent", (), G_SETUP, "The PC agent the tablet talks to", "pc-agent status|token|rotate-token|firewall|allow-power on|off", h_pc_agent),
    Command("battery-guard", ("battery", "charge"), G_SETUP, "Keep the battery between 45 and 80 %", "battery-guard check|status|on|off", h_battery_guard),
    Command("shortcut", ("install-shortcut", "desktop", "install-desktop-shortcut"), G_SETUP, "Create the app-menu launcher", "shortcut [remove]", h_shortcut),
    Command("forget-host", (), G_SETUP, "Forget a pinned Wi-Fi SSH host key", "forget-host <ip>", h_forget_host),
    Command("menu", ("quick", "tablet-menu"), G_SETUP, "This menu", "menu", h_menu),
    Command("help", ("--help", "-h"), G_SETUP, "List the commands", "help", h_help),
    Command("version", ("--version",), G_SETUP, "Version", "version", h_version),
]

LOOKUP = {}
for _cmd in COMMANDS:
    for _name in (_cmd.name,) + tuple(_cmd.aliases):
        LOOKUP[_name] = _cmd
GROUP_ORDER = (G_TABLET, G_LINK, G_MANAGE, G_SETUP)


def help_text():
    lines = ["tablet [-s <device>] <command> [arguments]", ""]
    for group in GROUP_ORDER:
        lines.append(group + ":")
        for cmd in COMMANDS:
            if cmd.group == group:
                lines.append(f"  {cmd.name:<14} {cmd.summary}")
        lines.append("")
    lines += ["-s <device> picks a tablet (USB serial or wifi:<ip>) for this call; `tablet devices` selects one for good.",
              "Any other word is run inside the tablet's Linux, e.g. `tablet htop` (set it up with: tablet linux install).",
              "Details: tablet <command> --help, or see the usage lines in `tablet menu`."]
    return "\n".join(lines)


def menu(read=input):
    """Grouped text menu built from COMMANDS: pick a number, then give any arguments."""
    entries = [c for c in COMMANDS if c.name not in ("help", "version", "menu")]
    while True:
        print()
        number = 0
        for group in GROUP_ORDER:
            print(group + ":")
            for cmd in entries:
                if cmd.group == group:
                    number += 1
                    print(f"  {number:>2}) {cmd.name:<14} {cmd.summary}")
        choice = read("\nNumber (or q to quit): ").strip().lower()
        if choice in ("q", "quit", "exit", "0", ""):
            return 0
        ordered = [c for g in GROUP_ORDER for c in entries if c.group == g]
        if not choice.isdigit() or not 1 <= int(choice) <= len(ordered):
            print("Not a menu number.")
            continue
        cmd = ordered[int(choice) - 1]
        extra = read(f"Arguments for `{cmd.usage}` (Enter for none): ")
        run([cmd.name] + shlex.split(extra))
        read("\nPress Enter to continue...")


# --- entry point ------------------------------------------------------------------------------------------------
def resolve(argv):
    """-> (Command, remaining args). Unknown words run in the tablet's Linux."""
    if not argv:
        return LOOKUP["menu" if sys.stdin.isatty() else "help"], []
    name, rest = argv[0], argv[1:]
    if name in LOOKUP:
        return LOOKUP[name], rest
    return LOOKUP["run"], argv


def run(argv):
    try:
        command, rest = resolve(argv)
        if rest and rest[0] in ("--help", "-h") and command.name not in ("install", "update", "help"):
            print(f"tablet {command.usage}\n{command.summary}")
            return 0
        return command.handler(rest) or 0
    except UsageError as exc:
        print(exc, file=sys.stderr)
        return 2
    except SystemExit as exc:                      # argparse --help / usage errors
        return exc.code if isinstance(exc.code, int) else 0
    except KeyboardInterrupt:
        return 130
    except Exception as exc:                       # noqa: BLE001 - one place that turns errors into short messages
        return report_error(exc)


def report_error(exc):
    from . import installer
    friendly = (link.LinkError, adb_mod.AdbError, actions.ValidationError, speakers.SpeakerError, screen.ScreenError,
                store.StoreError, installer.InstallError, ValueError)
    if isinstance(exc, friendly):
        print(f"tablet: {exc}", file=sys.stderr)
        return 1
    raise exc


def main(argv=None):
    compat.safe_console()
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("-s", "--device"):
        if len(argv) < 2:
            print("tablet: -s needs a device (USB serial or wifi:<ip>)", file=sys.stderr)
            return 2
        config.set_runtime_device(argv[1])
        argv = argv[2:]
    return run(argv)
