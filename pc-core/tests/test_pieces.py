import os
import socket
import threading
import time
import unittest

import helpers
from helpers import FakeTablet, TOKEN
from mytablet import cli, config, link, screen, service, speakers, wifi


class RemixTests(unittest.TestCase):
    STEREO = bytes([1, 0, 2, 0, 3, 0, 4, 0])      # frames (L=1,R=2) (L=3,R=4) as s16le

    def test_left_right_both(self):
        self.assertEqual(speakers.remix(self.STEREO, "left"), bytes([1, 0, 1, 0, 3, 0, 3, 0]))
        self.assertEqual(speakers.remix(self.STEREO, "right"), bytes([2, 0, 2, 0, 4, 0, 4, 0]))
        self.assertEqual(speakers.remix(self.STEREO, "both"), self.STEREO)
        with self.assertRaises(ValueError):
            speakers.remix(self.STEREO, "centre")

    def test_partial_frame_is_dropped(self):
        self.assertEqual(len(speakers.remix(self.STEREO + b"\x09", "left")), 8)

    def test_channel_assignment_never_gives_the_right_to_the_first(self):
        self.assertEqual(speakers.assign_channels(["a"]), {"a": "both"})
        self.assertEqual(speakers.assign_channels(["a", "b"]), {"a": "left", "b": "right"})
        three = speakers.assign_channels(["a", "b", "c"])
        self.assertEqual(three["a"], "left")
        self.assertNotIn("right", [three["a"]])
        self.assertEqual(speakers.assign_channels(["a", "b"], {"b": "both"})["b"], "both")
        with self.assertRaises(speakers.SpeakerError):
            speakers.assign_channels(["a"], {"a": "up"})

    def test_handshake_and_key_extraction(self):
        self.assertEqual(speakers.handshake("abc123"), b"KEY abc123\n")
        with self.assertRaises(speakers.SpeakerError):
            speakers.handshake("bad key\n")
        self.assertEqual(speakers.extract_key({"data": {"key": "k1k1k1"}}), "k1k1k1")
        self.assertEqual(speakers.extract_key({"message": "OK deadbeef"}), "deadbeef")


class PcmServer:
    def __init__(self, expect_key=False):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(2)
        self.port = self.sock.getsockname()[1]
        self.received = b""
        self.expect_key = expect_key
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        conn, _ = self.sock.accept()
        conn.settimeout(3)
        try:
            while True:
                data = conn.recv(4096)
                if not data:
                    break
                self.received += data
        except OSError:
            pass


class SinkTests(helpers.ConfigDirCase):
    def wait_for(self, predicate):
        for _ in range(60):
            if predicate():
                return True
            time.sleep(0.05)
        return False

    def test_usb_style_sink_sends_remixed_audio(self):
        server = PcmServer()
        sink = speakers.Sink("t", "left", lambda: socket.create_connection(("127.0.0.1", server.port)), lambda t: None)
        sink.start()
        sink.push(RemixTests.STEREO)
        self.assertTrue(self.wait_for(lambda: len(server.received) >= 8))
        sink.stop()
        self.assertEqual(server.received, bytes([1, 0, 1, 0, 3, 0, 3, 0]))

    def test_wifi_connector_sends_key_first_and_reuses_it(self):
        tablet = FakeTablet(replies={"speakers": {"success": True, "message": "OK", "data": {"key": "sekret99"}}})
        self.addCleanup(tablet.close)
        lk = link.Link(tablet.url, "wifi", "t", TOKEN)
        server = PcmServer()
        connect = speakers.wifi_connector(lk, "127.0.0.1", server.port)
        sock = connect()
        sock.sendall(b"AUDIO")
        sock.close()
        self.assertTrue(self.wait_for(lambda: server.received.endswith(b"AUDIO")))
        self.assertEqual(server.received, b"KEY sekret99\nAUDIO")
        self.assertEqual([a["op"] for a in tablet.actions], ["open"])

    def test_sink_reconnects_after_failure(self):
        attempts = []

        def connector():
            attempts.append(1)
            if len(attempts) < 3:
                raise OSError("down")
            return socket.create_connection(("127.0.0.1", server.port))
        server = PcmServer()
        sink = speakers.Sink("t", "both", connector, lambda t: None)
        sink.start()
        sink.push(b"\x00\x00\x00\x00")
        self.assertTrue(self.wait_for(lambda: len(server.received) == 4))
        sink.stop()
        self.assertGreaterEqual(len(attempts), 3)


PLASMA5 = """Output: 1 eDP-1
\tenabled
\tconnected
\tpriority 1
\tGeometry: 0,0 1600x900
Output: 2 HDMI-A-1
\tdisabled
\tGeometry: 0,0 1920x1080
"""
PLASMA6 = ("\x1b[01;32mOutput: \x1b[0;0m1 DP-2 enabled connected priority 2 Panel Modes: 0:2560x1440@60* Geometry: 1920,0 2560x1440 Scale: 1\n"
           "Output: 2 eDP-1 enabled connected priority 1 Panel Geometry: 0,200 1920x1080 Scale: 1\n"
           "Output: 3 Virtual-TabletScreen enabled connected priority 3 Geometry: 4480,0 800x480\n")


class ScreenMathTests(unittest.TestCase):
    def test_parse_both_layouts(self):
        old = screen.parse_outputs(PLASMA5)
        self.assertEqual([(o.name, o.x, o.y, o.width, o.height, o.enabled) for o in old],
                         [("eDP-1", 0, 0, 1600, 900, True), ("HDMI-A-1", 0, 0, 1920, 1080, False)])
        new = screen.parse_outputs(PLASMA6)
        self.assertEqual([o.name for o in new], ["DP-2", "eDP-1", "Virtual-TabletScreen"])
        self.assertEqual((new[0].x, new[0].width), (1920, 2560))

    def test_primary_is_priority_one_and_never_virtual(self):
        self.assertEqual(screen.pick_primary(screen.parse_outputs(PLASMA6)).name, "eDP-1")
        self.assertEqual(screen.pick_primary(screen.parse_outputs(PLASMA5)).name, "eDP-1")
        with self.assertRaises(screen.ScreenError):
            screen.pick_primary([])

    def test_positions_use_real_geometry(self):
        primary = screen.parse_outputs(PLASMA6)[1]          # 0,200 1920x1080
        self.assertEqual(screen.virtual_position("right", primary, 1280, 800), (1920, 200))
        self.assertEqual(screen.virtual_position("left", primary, 1280, 800), (-1280, 200))
        self.assertEqual(screen.virtual_position("top", primary, 1280, 800), (0, -600))
        self.assertEqual(screen.virtual_position("bottom", primary, 1280, 800), (0, 1280))
        self.assertEqual(screen.virtual_position("above", primary, 800, 480), (0, -280))
        with self.assertRaises(screen.ScreenError):
            screen.virtual_position("diagonal", primary, 1, 1)

    def test_size_helpers(self):
        self.assertEqual(screen.landscape((800, 1280)), (1280, 800))
        self.assertEqual(screen.parse_size("1280x800"), (1280, 800))
        with self.assertRaises(screen.ScreenError):
            screen.parse_size("big")


class WifiTests(helpers.ConfigDirCase):
    def test_nmcli_parsing_with_escaped_colon(self):
        text = "no:802-3-ethernet:Wired\nyes:802-11-wireless:Cafe\\: Free\n"
        self.assertEqual(wifi.parse_nmcli_active(text), "Cafe: Free")
        self.assertIsNone(wifi.parse_nmcli_active("no:802-11-wireless:x\n"))

    def test_netsh_parsing(self):
        self.assertEqual(wifi.parse_netsh_ssid("    Name : Wi-Fi\n    SSID                   : Home\n    BSSID : aa\n"), "Home")
        self.assertEqual(wifi.parse_netsh_profile("    Key Content            : hunter22\n"), "hunter22")
        self.assertEqual(wifi.security_for("x"), "WPA-PSK")
        self.assertEqual(wifi.security_for(""), "NONE")

    def test_sync_sends_over_usb_only_and_writes_no_files(self):
        tablet = FakeTablet()
        self.addCleanup(tablet.close)
        net = wifi.Network("Home", "hunter22", "WPA-PSK")
        tmp_before = set(os.listdir(os.path.dirname(config.private_temp_dir())))
        usb = link.Link(tablet.url, "usb", "t", TOKEN, serial="S")
        self.assertIn("Synced", wifi.sync(usb, net))
        self.assertEqual(tablet.actions[-1], {"action": "wifi_sync", "ssid": "Home", "psk": "hunter22", "security": "WPA-PSK"})
        lan = link.Link(tablet.url, "wifi", "t", TOKEN, ip="1.2.3.4")
        self.assertIn("only sent over USB", wifi.sync(lan, net))
        self.assertEqual(len(tablet.actions), 1)
        for folder, _, files in os.walk(config.config_dir()):
            for name in files:
                self.assertNotIn("hunter22", open(os.path.join(folder, name), errors="ignore").read())
        if os.name != "nt":
            for folder, _, files in os.walk(config.config_dir()):
                for name in files:
                    self.assertEqual(os.stat(os.path.join(folder, name)).st_mode & 0o077, 0, name)

    def test_unrooted_tablet_skips_sync(self):
        tablet = FakeTablet(root=False)
        self.addCleanup(tablet.close)
        usb = link.Link(tablet.url, "usb", "t", TOKEN, serial="S")
        self.assertIn("rooted", wifi.sync(usb, wifi.Network("H", "p", "WPA-PSK")))
        self.assertEqual(tablet.actions, [])


class ServiceTests(helpers.ConfigDirCase):
    def test_guard_hysteresis(self):
        d = service.guard_decision
        self.assertEqual(d(80, "charging"), "pause")
        self.assertEqual(d(95, "unknown"), "pause")
        self.assertIsNone(d(80, "paused"))
        self.assertIsNone(d(60, "paused"))
        self.assertIsNone(d(60, "charging"))
        self.assertEqual(d(45, "paused"), "resume")
        self.assertIsNone(d(45, "charging"))

    def test_apply_guard_pauses_and_records_state(self):
        tablet = FakeTablet()
        self.addCleanup(tablet.close)
        tablet.verifier = tablet.verifier
        lk = link.Link(tablet.url, "usb", "t", TOKEN, serial="S")
        lk.status = lambda: {"battery": {"percent": 85}, "root": True}
        self.assertIn("paused", service.apply_guard(lk))
        self.assertEqual(tablet.actions[-1], {"action": "charging", "enable": False})
        self.assertEqual(service.guard_state(), "paused")

    def test_unit_quotes_paths(self):
        text = service.unit_text("/usr/bin/python3", "/home/a b/my repo/tablet")
        self.assertIn('ExecStart="/usr/bin/python3" "/home/a b/my repo/tablet" service run', text)
        self.assertEqual(service.systemd_quote('a"b%'), '"a\\"b%%"')


OLD_COMMANDS = """update upgrade uninstall remove revert forget-host store rootless panel pc-agent shortcut install-shortcut
desktop ui gui dashboard web devices devs list doctor check diag diagnose battery-guard battery charge terminal term ssh console
shell connect menu quick run exec status help --help -h tablet-menu tablet-devices tablet-doctor tablet-terminal tablet-dashboard
tablet-panel tablet-rootless tablet-store tablet-daemon tablet-term tablet-ssh tablet-cmd install-desktop-shortcut sync-wifi
second-screen stereo-speakers speakers screensaver ambient radio yt watch alarm cctv security-camera anime server-mode screen
screen-ctrl volume set-volume debloat debloat-tablet play play-sound retro-store auto-downloader server-status my-tablet-server
install""".split()


class CliTests(helpers.ConfigDirCase):
    def test_every_old_command_name_resolves_to_a_real_command(self):
        for name in OLD_COMMANDS:
            command, rest = cli.resolve([name])
            self.assertTrue(command.name != "run" or name in ("run", "exec", "tablet-cmd"), name)

    def test_unknown_words_run_in_the_tablets_linux(self):
        command, rest = cli.resolve(["hermes", "chat"])
        self.assertEqual((command.name, rest), ("run", ["hermes", "chat"]))

    def test_table_is_consistent(self):
        names = [n for c in cli.COMMANDS for n in (c.name,) + tuple(c.aliases)]
        self.assertEqual(len(names), len(set(names)))
        for c in cli.COMMANDS:
            self.assertTrue(callable(c.handler))
            self.assertIn(c.group, cli.GROUP_ORDER)

    def test_device_option_is_applied(self):
        self.assertEqual(cli.main(["-s", "XYZ", "version"]), 0)
        self.assertEqual(config.selected_device(), "XYZ")

    def test_menu_runs_a_command_from_the_table(self):
        answers = iter(["1", "", "", "q"])
        calls = []
        original = cli.run
        cli.run = lambda argv: calls.append(argv) or 0
        try:
            cli.menu(read=lambda prompt: next(answers))
        finally:
            cli.run = original
        self.assertEqual(calls, [["status"]])

    def test_no_device_messages_are_short(self):
        from mytablet import adb as adb_mod
        original = adb_mod.subprocess_runner
        adb_mod.subprocess_runner = lambda argv, timeout, stdin=None: adb_mod.Result(127, "", "adb: command not found")
        try:
            import io
            import contextlib
            for argv in (["status"], ["volume", "50"], ["install", "-y"], ["yt", "x"], ["devices"]):
                err, out = io.StringIO(), io.StringIO()
                with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
                    cli.main(list(argv))
                text = err.getvalue() + out.getvalue()
                self.assertLess(len(text.splitlines()), 4, (argv, text))
                self.assertNotIn("Traceback", text)
        finally:
            adb_mod.subprocess_runner = original


if __name__ == "__main__":
    unittest.main()
