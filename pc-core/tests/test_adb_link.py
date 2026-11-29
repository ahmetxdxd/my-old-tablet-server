import threading
import unittest

import helpers
from helpers import FakeRunner, FakeTablet, TOKEN
from mytablet import adb as adb_mod
from mytablet import config, link


def make_adb(devices):
    runner = FakeRunner(devices)
    return adb_mod.Adb(runner), runner


class FindTabletTests(unittest.TestCase):
    def test_none_attached(self):
        adb, _ = make_adb({})
        self.assertIsNone(adb_mod.find_tablet(adb))

    def test_phone_is_never_picked_even_if_first(self):
        adb, _ = make_adb({"PHONE": {}, "TAB": {"app": True}})
        self.assertEqual(adb_mod.find_tablet(adb), "TAB")

    def test_chroot_holder_wins_over_app_holder(self):
        adb, _ = make_adb({"A": {"app": True}, "B": {"linux": True}})
        self.assertEqual(adb_mod.find_tablets(adb), ["B", "A"])

    def test_model_name_is_not_used(self):
        adb, _ = make_adb({"X": {"probe": {"model": "SM-T210"}}})
        self.assertIsNone(adb_mod.find_tablet(adb))

    def test_unauthorized_devices_are_ignored(self):
        adb, _ = make_adb({"X": {"state": "unauthorized", "app": True}})
        self.assertIsNone(adb_mod.find_tablet(adb))

    def test_explicit_choice_wins_when_attached(self):
        adb, _ = make_adb({"A": {"app": True}, "B": {"app": True}})
        self.assertEqual(adb_mod.resolve_serial(adb, "B"), "B")

    def test_one_adb_call_per_device(self):
        adb, runner = make_adb({"A": {"app": True}})
        adb_mod.find_tablets(adb)
        self.assertEqual(sum(1 for c in runner.calls if "shell" in c), 1)

    def test_install_target_errors_and_choices(self):
        with self.assertRaisesRegex(adb_mod.AdbError, "No tablet"):
            adb_mod.pick_install_target(make_adb({})[0])
        with self.assertRaisesRegex(adb_mod.AdbError, "More than one"):
            adb_mod.pick_install_target(make_adb({"A": {}, "B": {}})[0])
        self.assertEqual(adb_mod.pick_install_target(make_adb({"A": {}})[0]), "A")
        self.assertEqual(adb_mod.pick_install_target(make_adb({"A": {}, "B": {"app": True}})[0]), "B")
        self.assertEqual(adb_mod.pick_install_target(make_adb({"A": {}, "B": {}})[0], "A"), "A")

    def test_probe_parsing(self):
        adb, _ = make_adb({"A": {"app": True, "root": True, "probe": {"cap": "55", "temp": "452"}}})
        info = adb.probe("A")
        self.assertEqual((info.battery, info.temp_c, info.root, info.app, info.ip, info.size, info.app_version),
                         (55, 45.2, True, True, "192.168.1.50", (800, 1280), "3.0.0"))


class LinkTests(helpers.ConfigDirCase):
    def setUp(self):
        super().setUp()
        self.tablet = FakeTablet()
        self.addCleanup(self.tablet.close)

    def wifi(self, token=TOKEN):
        return link.Link(self.tablet.url, "wifi", "test", token)

    def test_signed_status_and_action(self):
        lk = self.wifi()
        self.assertTrue(lk.status()["root"])
        self.assertTrue(lk.action("volume", level=50)["success"])
        self.assertEqual(self.tablet.actions[-1], {"action": "volume", "level": 50})

    def test_wrong_token_gives_pairing_hint(self):
        with self.assertRaisesRegex(link.LinkError, "pair"):
            self.wifi("00" * 32).status()

    def test_clock_skew_is_compensated(self):
        self.tablet.clock_skew = 600
        self.assertTrue(self.wifi().status())

    def test_unreachable_message_is_short(self):
        lk = link.Link("http://127.0.0.1:9", "wifi", "dead", TOKEN)
        with self.assertRaisesRegex(link.LinkError, "does not answer"):
            lk.status()
        self.assertIsNone(lk.ping())

    def test_usb_link_forwards_a_free_port_and_reuses_it(self):
        adb, runner = make_adb({"A": {"app": True}})
        first = link.usb_link(adb, "A", TOKEN)
        second = link.usb_link(adb, "A", TOKEN)
        self.assertEqual(first.base_url, second.base_url)
        self.assertEqual(len(runner.forwards), 1)
        self.assertEqual(runner.forwards[0][2], 5057)
        self.assertNotEqual(runner.forwards[0][1], 22)

    def test_usb_preferred_over_wifi_and_wifi_used_when_no_usb(self):
        config.token()
        adb, _ = make_adb({"A": {"app": True}})
        self.assertEqual(link.connect(None, adb).kind, "usb")
        empty, _ = make_adb({})
        self.assertEqual(link.connect("wifi:127.0.0.1", empty).kind, "wifi")
        with self.assertRaisesRegex(link.LinkError, "No tablet found"):
            link.connect(None, empty)

    def test_wait_job_reports_failure(self):
        self.tablet.replies["store_job"] = {"success": True, "message": "x", "data": {"running": False, "ok": False, "message": "Failed: disk full"}}
        with self.assertRaisesRegex(link.LinkError, "disk full"):
            self.wifi().wait_job(sleep=lambda s: None)


if __name__ == "__main__":
    unittest.main()
