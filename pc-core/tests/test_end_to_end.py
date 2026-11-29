"""The two halves together: the real tablet server (android/server/server.py) in a subprocess, a fake Android
bridge speaking the real wire protocol, a fake `su` without root, and the real PC link talking to it over
the Wi-Fi path (plain HTTP to 127.0.0.1). Nothing between the PC code and the server is stubbed."""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import helpers  # noqa: F401  (puts the PC package on the path)
from mytablet import adb as adb_mod
from mytablet import link, panel_auth

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SERVER = os.path.join(REPO, "android", "server", "server.py")
TOKEN = "cd" * 32
BRIDGE_TOKEN = "bridge-secret"
BVNC_COMPONENT = "com.iiordanov.freebVNC/com.iiordanov.bVNC.RemoteCanvasActivity"


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class FakeAndroidBridge(threading.Thread):
    """The AndroidBridge wire protocol: one line "<token> <command> <argument>" -> one line "OK ..." / "ERR ..."."""

    def __init__(self):
        super().__init__(daemon=True)
        self.listener = socket.socket()
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(8)
        self.port = self.listener.getsockname()[1]
        self.calls = []
        self.saver = None
        self.saver_options = {"clock": 1, "battery": 1, "date": 1}
        self.recording = False
        self.speakers_open = False
        self.lock = threading.Lock()

    def run(self):
        while True:
            try:
                client, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self.serve, args=(client,), daemon=True).start()

    def serve(self, client):
        with client:
            line = client.makefile(encoding="utf-8").readline().rstrip("\n")
            parts = line.split(" ", 2)
            token, command = parts[0], parts[1] if len(parts) > 1 else ""
            argument = parts[2].strip() if len(parts) > 2 else ""
            reply = "ERR unauthorized" if token != BRIDGE_TOKEN else self.handle(command, argument)
            client.sendall((reply + "\n").encode())

    def handle(self, command, argument):
        with self.lock:
            self.calls.append((command, argument))
            if command == "screensaver":
                self.saver = None if argument == "stop" else argument
                return "OK"
            if command == "screensaver-opt":
                name, value = argument.split()
                self.saver_options[name] = 1 if value == "on" else 0
                return "OK"
            if command == "screensaver-state":
                if not self.saver:
                    return "OK off"
                o = self.saver_options
                return f"OK on {self.saver} clock={o['clock']} battery={o['battery']} date={o['date']}"
            if command == "cctv":
                if argument.startswith("start"):
                    self.recording = True
                elif argument == "stop":
                    self.recording = False
                elif argument == "status":
                    return f"OK {'recording' if self.recording else 'stopped'} 3 120"
                return "OK"
            if command == "speakers":
                self.speakers_open = argument == "open"
                return "OK 0123456789abcdef" if self.speakers_open else "OK"
            return self.simple(command, argument)

    @staticmethod
    def simple(command, argument):
        if command == "volume":
            return f"OK Volume {argument}%"
        if command == "get-brightness":
            return "OK 128"
        if command == "battery":
            return "OK 80 305 3"
        if command == "model":
            return "OK FakeCo Tab"
        if command == "audio-state":
            return "OK idle"
        if command == "packages":
            return "OK org.videolan.vlc com.mytabletserver.panel"
        if command == "wifi-ip":
            return "OK 192.168.1.50"
        if command == "screen-off":
            return "ERR needs root"
        return "OK" if command in {"brightness", "play-url", "stop-audio", "tone", "view", "panel", "home"} else "ERR unknown command"

    def commands(self, name):
        with self.lock:
            return [argument for command, argument in self.calls if command == name]


@unittest.skipIf(sys.platform == "win32", "the tablet server is Linux/Android only (statvfs, tzset)")
class EndToEndTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="mytablet-e2e-")
        cls.bridge = FakeAndroidBridge()
        cls.bridge.start()
        cls.port = free_port()
        cls.make_fake_su()
        cls.video = os.path.join(cls.tmp, "loop.mp4")
        open(cls.video, "wb").close()
        config_path = os.path.join(cls.tmp, "files", "etc", "tablet-panel", "config.json")
        os.makedirs(os.path.dirname(config_path))
        with open(config_path, "w", encoding="utf-8") as handle:
            json.dump({"token": TOKEN}, handle)
        env = dict(os.environ, TABLET_PANEL_PORT=str(cls.port), TABLET_PANEL_CONFIG=config_path,
                   TABLET_FILES_DIR=os.path.join(cls.tmp, "files"), TABLET_DROP_DIR=os.path.join(cls.tmp, "drop"),
                   TABLET_ALARM_DIR=os.path.join(cls.tmp, "alarms"), TABLET_BRIDGE_PORT=str(cls.bridge.port),
                   TABLET_BRIDGE_TOKEN=BRIDGE_TOKEN, TABLET_APP_VERSION="3.0.0-test", HERMES_HOME=os.path.join(cls.tmp, "hermes"),
                   HOME=os.path.join(cls.tmp, "home"), PATH=os.path.join(cls.tmp, "bin") + os.pathsep + os.environ["PATH"])
        os.makedirs(env["HOME"])
        cls.log = open(os.path.join(cls.tmp, "server.log"), "w")
        cls.server = subprocess.Popen([sys.executable, "-u", SERVER], env=env, cwd=os.path.dirname(SERVER),
                                      stdout=cls.log, stderr=subprocess.STDOUT)
        cls.wait_until_up()
        patcher = mock.patch.object(adb_mod, "TABLET_PORT", cls.port)
        patcher.start()
        cls.addClassCleanup(patcher.stop)
        cls.lk = link.wifi_link("127.0.0.1", TOKEN)

    @classmethod
    def make_fake_su(cls):
        os.makedirs(os.path.join(cls.tmp, "bin"))
        path = os.path.join(cls.tmp, "bin", "su")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("#!/bin/sh\necho 'su: not allowed' >&2\nexit 1\n")
        os.chmod(path, 0o755)

    @classmethod
    def wait_until_up(cls):
        deadline = time.time() + 30
        while time.time() < deadline:
            if cls.server.poll() is not None:
                break
            try:
                socket.create_connection(("127.0.0.1", cls.port), timeout=0.5).close()
                return
            except OSError:
                time.sleep(0.2)
        cls.tearDownClass()
        raise RuntimeError("the tablet server did not start")

    @classmethod
    def tearDownClass(cls):
        server = getattr(cls, "server", None)
        if server and server.poll() is None:
            server.terminate()
            try:
                server.wait(10)
            except subprocess.TimeoutExpired:
                server.kill()
        if getattr(cls, "log", None):
            cls.log.close()
        if cls.bridge:
            cls.bridge.listener.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # ---- identity and status ------------------------------------------------------------------
    def test_ping_identifies_the_tablet_without_a_signature(self):
        ping = self.lk.ping()
        self.assertEqual(ping["app"], "my-tablet-server")
        self.assertEqual(ping["version"], 3)
        self.assertEqual(ping["id"], panel_auth.fingerprint(TOKEN))
        self.assertEqual(ping["model"], "FakeCo Tab")

    def test_signed_status_has_the_fields_the_pc_reads(self):
        status = self.lk.status()
        self.assertIs(status["root"], False)
        self.assertIs(status["linux"]["installed"], False)
        self.assertEqual(status["battery"]["percent"], 80)
        self.assertEqual(status["temp_c"], 30.5)
        self.assertEqual(status["audio"], "idle")
        self.assertEqual((status["version"], status["app_version"]), (3, "3.0.0-test"))
        self.assertEqual(status["brightness"]["value"], 128)
        self.assertIn("recording", status["cctv"])
        self.assertIn("on", status["screensaver"])

    # ---- actions through link.remote_action -----------------------------------------------------
    def act(self, action, /, **args):
        return link.remote_action(action, _link=self.lk, **args)

    def test_volume_brightness_and_validation_message(self):
        self.assertTrue(self.act("volume", level=40)["success"])
        self.assertEqual(self.bridge.commands("volume")[-1], "40")
        self.assertTrue(self.act("brightness", level=100)["success"])
        bad = self.act("volume", level=500)
        self.assertFalse(bad["success"])
        self.assertIn("between 0 and 100", bad["message"])    # the 400 body reaches the PC, not a generic HTTP error

    def test_radio_and_alarm(self):
        self.assertTrue(self.act("radio", genre="jazz")["success"])
        self.assertTrue(self.bridge.commands("play-url")[-1].startswith("http://stream.srg-ssr.ch"))
        self.assertTrue(self.act("alarm_play")["success"])
        self.assertIn("tone", [c for c, _ in self.bridge.calls])
        self.assertTrue(self.act("alarm_stop")["success"])
        self.assertTrue(self.act("alarm_list")["success"])

    def test_screensaver_and_its_option(self):
        self.assertTrue(self.act("screensaver", path=self.video)["success"])
        self.assertEqual(self.bridge.commands("screensaver")[-1], self.video)
        self.assertTrue(self.act("screensaver_option", name="clock", value="off")["success"])
        state = self.lk.status()["screensaver"]
        self.assertEqual((state["on"], state["path"], state["clock"], state["battery"]), (True, self.video, False, True))
        self.assertTrue(self.act("screensaver_stop")["success"])
        self.assertFalse(self.lk.status()["screensaver"]["on"])

    def test_cctv_status_reads_the_apps_reply(self):
        result = self.act("cctv", op="status")
        self.assertTrue(result["success"])
        self.assertIn("recording", result["data"])
        self.assertTrue(self.act("cctv", op="start", max_gb=2, seg_min=5)["success"])
        self.assertIn("start 2 5", self.bridge.commands("cctv"))
        self.assertTrue(self.act("cctv", op="status")["data"]["recording"])
        self.assertTrue(self.act("cctv", op="stop")["success"])

    def test_store_listing_and_a_failing_job_surface_to_the_pc(self):
        listing = self.act("store_list")["data"]
        ids = [item["id"] for item in listing["items"]]
        self.assertIn("yt-dlp", ids)
        self.assertNotIn("rootfs", ids)
        self.assertEqual(next(i for i in listing["items"] if i["id"] == "vlc")["installed"], "2.0.6")
        self.assertTrue(self.act("store_install", id="python")["success"])
        with self.assertRaises(link.LinkError) as caught:
            self.lk.wait_job(sleep=lambda _s: None)
        self.assertIn("cannot be installed", str(caught.exception))
        job = self.act("store_job")["data"]
        self.assertEqual((job["running"], job["ok"]), (False, False))

    def test_speakers_open_returns_the_key_and_close_works(self):
        opened = self.act("speakers", op="open")
        self.assertEqual(opened["data"]["key"], "0123456789abcdef")
        from mytablet import speakers
        self.assertEqual(speakers.extract_key(opened), "0123456789abcdef")
        self.assertTrue(self.act("speakers", op="close")["success"])
        self.assertFalse(self.bridge.speakers_open)

    def test_screen_off_without_root_passes_the_apps_refusal_on(self):
        result = self.act("screen_off")
        self.assertEqual((result["success"], result["message"]), (False, "needs root"))

    def test_status_text_and_logs(self):
        text = self.act("status_text")
        self.assertTrue(text["success"])
        self.assertIn("MY TABLET SERVER", text["message"])
        self.assertIn("Root            : no", text["message"])
        self.assertTrue(self.act("logs")["success"])

    def test_wifi_second_screen_viewer_launch(self):
        url = "vnc://192.168.1.2:5900?VncPassword=secret"
        self.assertTrue(self.act("app", app="bvnc", url=url)["success"])
        self.assertEqual(self.bridge.commands("view")[-1], f"{BVNC_COMPONENT} {url}")
        refused = self.act("app", app="bvnc", url="http://example.com")
        self.assertFalse(refused["success"])

    def test_linux_works_without_root_and_root_only_actions_refuse(self):
        status = self.act("linux", op="status")
        self.assertTrue(status["success"])
        self.assertIs(status["data"]["installed"], False)
        self.assertEqual(status["data"]["mode"], "proot")     # Linux itself works without root
        for name, args in (("linux", {"op": "ssh_key", "key": "ssh-ed25519 " + "A" * 40}), ("run", {"argv": ["ls"]}),
                           ("linux", {"op": "start"})):
            result = self.act(name, **args)
            self.assertEqual((result["success"], result["message"]), (False, "Linux is not installed."), name)
        for name, args in (("debloat", {}), ("charging", {"enable": True}), ("adb_tcp", {"enable": True}),
                           ("set_clock", {"epoch": 1_800_000_000, "zone": "UTC"}),
                           ("wifi_sync", {"ssid": "home", "psk": "password1", "security": "WPA-PSK"}),
                           ("mode", {"mode": "android"}), ("screen_on", {})):
            result = self.act(name, **args)
            self.assertFalse(result["success"], name)
            self.assertEqual(result["message"], "This needs a rooted tablet.", name)

    def test_unknown_action_is_refused_cleanly(self):
        result = self.act("format_everything")
        self.assertFalse(result["success"])
        self.assertEqual(result["message"], "unknown action")

    def test_pair_validates_its_arguments_and_accepts_the_real_ones(self):
        result = self.act("pair", pc_url="not a url", token="x")
        self.assertFalse(result["success"])
        self.assertTrue(result["message"])
        self.assertTrue(self.act("pair", pc_url="http://192.168.1.50:5056", token=TOKEN)["success"])
        self.assertEqual(self.lk.status()["version"], 3)    # the same token: still paired

    def test_the_dashboards_allow_list_builds_requests_the_tablet_accepts(self):
        from mytablet import actions
        bodies = {"screensaver_option": {"name": "battery", "value": "off"}, "volume": {"level": 20},
                  "radio": {"genre": "chill"}, "cctv": {"op": "status"}, "anime": {"what": "stop"},
                  "alarm_list": {}, "status_text": {}, "open_panel": {}}
        for name, body in bodies.items():
            result = actions.run_tablet_action(name, body, self.lk)
            self.assertTrue(result["success"], f"{name}: {result.get('message')}")

    def test_the_installers_panel_archive_has_everything_the_tablet_app_needs(self):
        import tarfile
        from mytablet import installer
        archive = os.path.join(self.tmp, "panel.tar.gz")
        installer.build_panel_archive(REPO, archive)
        with tarfile.open(archive) as tar:
            names = set(tar.getnames())
        for needed in ("server.py", "panel/index.html", "panel/core.js", "panel/widgets.json", "panel/tools.json",
                       "panel/strings.json", "panel/templates.json", "panel/widgets/time.js", "hub.py", "tools.py", "catalog.json", "rootless/sitecustomize.py", "sh/debloat_packages.txt",
                       "sh/03_setup_rootfs.sh", "sh/chroot-bin/console", "sh/config/sshd_config", "features/audio.py"):
            self.assertIn(needed, names)
        self.assertFalse([n for n in names if n.startswith("tests/") or "__pycache__" in n])

    # ---- a client that does not know the token ----------------------------------------------------
    def test_wrong_token_is_rejected_and_never_runs_anything(self):
        stranger = link.wifi_link("127.0.0.1", "ee" * 32)
        before = len(self.bridge.calls)
        with self.assertRaises(link.LinkError) as caught:
            stranger.action("volume", level=5)
        self.assertIn("pairing token", str(caught.exception))
        self.assertEqual(len(self.bridge.calls), before)
        self.assertIsNotNone(stranger.ping())      # the identity endpoint is open to the LAN by design


if __name__ == "__main__":
    unittest.main()
