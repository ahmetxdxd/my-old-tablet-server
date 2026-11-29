"""tablet setup: a fresh PC and a fresh tablet to a working panel, one question at a time.

Steps: adb -> find the tablet -> install or update the app (root extras are offered by the installer)
-> the PC service -> pairing (USB installs pair by themselves; Wi-Fi-only tablets type a code)
-> a first set of pages -> done. Every step can be skipped and re-run; nothing is wiped.
"""

import json
import os
import sys
import time

from . import config, paths

PANEL_TEMPLATES = paths.repo_path("android", "server", "panel", "templates.json")


class Wizard:
    def __init__(self, ask=None, read=None, out=None, sleep=time.sleep):
        from .cli import ask_yes_no
        self.ask = ask or ask_yes_no
        self.read = read or (lambda prompt: input(prompt) if sys.stdin.isatty() else "")
        self.out = out or print
        self.sleep = sleep

    @staticmethod
    def interactive():
        return sys.stdin.isatty()

    def step(self, number, total, title):
        self.out(f"\n[{number}/{total}] {title}")

    # -- 1. adb
    def check_adb(self):
        from .adb import Adb
        adb = Adb()
        if adb.available():
            self.out("adb is installed.")
            return adb
        self.out("adb is not installed. It is only needed for USB: installing the app, root extras, second screen.")
        if os.name == "nt":
            self.out("Get \"SDK Platform-Tools\" from developer.android.com, unpack it and add the folder to PATH.")
        else:
            self.out("Install the package android-tools (Arch, Fedora) or adb (Debian, Ubuntu), then run tablet setup again.")
        return None

    # -- 2. find the tablet
    def find_tablet(self, adb, wait_seconds=90):
        from . import devices
        found = devices.scan(adb, wifi=True)
        if not found and adb and self.interactive():
            self.out("No tablet yet. Connect it with a USB cable and allow USB debugging on its screen.")
            self.out("Waiting (Ctrl+C to skip)...")
            deadline = time.time() + wait_seconds
            try:
                while not found and time.time() < deadline:
                    self.sleep(3)
                    found = devices.scan(adb, wifi=False)
            except KeyboardInterrupt:
                self.out("")
        ready = [d for d in found if d.get("state") in ("device", "online")]
        for d in found:
            if d.get("state") == "unauthorized":
                self.out(f"{d['id']}: tap \"Allow\" on the tablet's USB debugging question, then run tablet setup again.")
        if not ready:
            self.out("No tablet found. A tablet that already runs the app can pair over Wi-Fi in step 4.")
            return None
        tablet = next((d for d in ready if d.get("active")), ready[0])
        self.out(f"Found: {tablet.get('model', 'tablet')} ({tablet['id']}), Android {tablet.get('android', '?')}"
                 + (", rooted" if tablet.get("root") else ""))
        if not tablet.get("active"):
            config.set_active_device(tablet["id"])
        return tablet

    # -- 3. install or update
    def install(self, tablet):
        if tablet is None:
            self.out("Skipped: no tablet over USB.")
            return False
        if tablet["type"] != "usb":
            self.out("This tablet is reached over Wi-Fi; the app is already on it.")
            return True
        version = _version()
        if tablet.get("ours"):
            if tablet.get("app_version") == version:
                self.out(f"The app is installed and up to date ({version}).")
                return True
            if not self.ask(f"Update the tablet from {tablet.get('app_version') or 'an older version'} to {version}?", True):
                return True
            update = True
        else:
            if not self.ask("Install the app and its server on this tablet now? Nothing on it is wiped.", True):
                return False
            update = False
        from .cli import run_install
        try:
            return run_install([], update=update) == 0
        except Exception as exc:             # report and go on: the other steps still help
            self.out(f"The install stopped: {exc}")
            return False

    # -- 4. PC service and pairing
    def service(self):
        from . import service
        if service.agent_responding():
            self.out("The PC service is running.")
            return True
        if not self.ask("Install the PC service? It lets the tablet show this PC's status and control it.", True):
            return False
        self.out(service.install())
        for _ in range(10):
            if service.agent_responding():
                return True
            self.sleep(0.5)
        self.out("The service did not answer yet. Check it later with: tablet service status")
        return False

    def pair(self, tablet, service_ok):
        from . import link
        if tablet is not None and tablet["type"] == "usb" and tablet.get("ours"):
            try:
                if link.remote_action("tool_list").get("success"):
                    self.out("The tablet and this PC are paired.")
                    return True
            except Exception:
                pass
        if not service_ok:
            self.out("Pairing needs the PC service. Run tablet pair once it runs.")
            return False
        if not self.interactive():
            self.out("Pair it from a terminal: tablet pair")
            return False
        if not self.ask("Pair over Wi-Fi with a 6-digit code now?", True):
            return False
        from .toolcli import main_pair
        return main_pair([]) == 0

    # -- 5. pages
    def pages(self):
        try:
            with open(PANEL_TEMPLATES, encoding="utf-8") as fh:
                templates = json.load(fh)["templates"]
        except (OSError, ValueError, KeyError):
            return False
        self.out("The panel starts with these pages: Home, PC, Media, Tablet and a few more.")
        self.out("Add another ready-made page? Pick a number, or press Enter to keep the default set:")
        for i, t in enumerate(templates, 1):
            self.out(f"  {i:2}. {t['title']}")
        answer = self.read("Number: ").strip()
        if not answer:
            return True
        try:
            choice = templates[int(answer) - 1]
        except (ValueError, IndexError):
            self.out("Not a number from the list; keeping the default pages.")
            return True
        from . import link
        try:
            res = link.remote_action("layout_template", template=choice["id"])
        except Exception as exc:
            self.out(f"Could not reach the tablet: {exc}")
            return False
        self.out(res.get("message") or "Done.")
        return bool(res.get("success"))

    def run(self):
        total = 5
        self.out("My Old Tablet Server setup. Every step can be repeated later; nothing is wiped.")
        self.step(1, total, "Tools on this PC")
        adb = self.check_adb()
        self.step(2, total, "Find the tablet")
        tablet = self.find_tablet(adb)
        self.step(3, total, "The tablet app")
        installed = self.install(tablet)
        if installed and tablet is not None and tablet["type"] == "usb" and not tablet.get("ours"):
            tablet = dict(tablet, ours=True)
        self.step(4, total, "PC service and pairing")
        service_ok = self.service()
        paired = self.pair(tablet, service_ok)
        self.step(5, total, "Panel pages")
        if paired:
            self.pages()
        else:
            self.out("Skipped until the tablet is paired.")
        self.out("\nDone. Open the desktop app to arrange pages and tools:  tablet ui")
        if not paired:
            self.out("Still to do: pair the tablet (tablet pair).")
        return 0


def _version():
    try:
        with open(paths.repo_path("VERSION"), encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def main_setup(args):
    if args and args[0] in ("-h", "--help", "help"):
        print("usage: tablet setup\nWalks through adb, finding the tablet, installing the app, the PC service, "
              "pairing and the first pages.")
        return 0
    try:
        return Wizard().run()
    except KeyboardInterrupt:
        print("\nSetup stopped. Run tablet setup again any time.")
        return 130
