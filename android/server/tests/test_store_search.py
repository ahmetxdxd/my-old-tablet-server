"""The tablet's store and the PC: searching F-Droid through the PC, and files the PC sends."""

import hashlib
import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import helpers
from helpers import install_fakes, scratch_dir

import appstore
import config
import pclink
from common import ActionError, ValidationError

GOOD = {"id": "fdroid:org.example.radio", "name": "Radio", "package": "org.example.radio", "version": "2.0",
        "url": "https://f-droid.org/archive/org.example.radio_20.apk", "sha256": "a" * 64, "size": 123, "category": "Media"}


class FakePcLink:
    def __init__(self, reply):
        self.reply, self.paths = reply, []

    def request(self, method, path, payload=None):
        self.paths.append(path)
        return self.reply


class SearchTests(unittest.TestCase):
    def setUp(self):
        self.bridge, _ = install_fakes(self)
        self.bridge.replies["packages"] = "OK org.example.radio"
        appstore.forget_packages()
        original = pclink.PC
        self.addCleanup(setattr, pclink, "PC", original)
        self.addCleanup(config.save_config, {})
        appstore.SEARCH_RESULTS.clear()

    def search(self, items, query="radio"):
        config.save_config({"token": "ab" * 32, "pc_url": "http://192.168.1.9:5056"})
        pclink.PC = FakePcLink({"online": True, "data": {"items": items}})
        return appstore.search(query)

    def test_results_from_the_pc_are_listed_with_their_state_and_can_be_installed_later(self):
        found = self.search([GOOD])["items"]
        self.assertEqual([i["id"] for i in found], [GOOD["id"]])
        self.assertTrue(found[0]["installed"])
        self.assertEqual(found[0]["source"], "fdroid")
        self.assertIn("q=radio", pclink.PC.paths[0])
        self.assertEqual(appstore.find(GOOD["id"])["files"][0]["sha256"], "a" * 64)

    def test_answers_that_point_elsewhere_or_lack_a_checksum_are_dropped(self):
        bad = [dict(GOOD, url="https://evil.example/app.apk"), dict(GOOD, id="fdroid:x.y", sha256=""),
               dict(GOOD, id="vlc"), dict(GOOD, package="bad;rm -rf"), "junk"]
        self.assertEqual(self.search(bad)["items"], [])

    def test_searching_needs_a_paired_pc_and_two_letters(self):
        with self.assertRaises(ValidationError):
            self.search([GOOD], "r")
        config.save_config({})
        with self.assertRaisesRegex(ActionError, "pair"):
            appstore.search("radio")
        config.save_config({"token": "ab" * 32})
        pclink.PC = FakePcLink({"online": False, "error": "PC unreachable"})
        with self.assertRaisesRegex(ActionError, "PC unreachable"):
            appstore.search("radio")

    def test_open_and_remove_check_the_package_name(self):
        self.assertEqual(appstore.open_app("org.example.radio"), "Opened.")
        self.assertEqual(self.bridge.args("launch"), ["org.example.radio"])
        self.bridge.replies["uninstall"] = "OK Confirm the removal on the screen."
        self.assertIn("Confirm", appstore.uninstall_app("org.example.radio"))
        for bad in ("", "x", "a;reboot", None):
            with self.assertRaises(ValidationError):
                appstore.open_app(bad)


class DebloatThroughThePcTests(unittest.TestCase):
    def setUp(self):
        install_fakes(self, with_root=False)
        original = pclink.PC
        self.addCleanup(setattr, pclink, "PC", original)
        self.addCleanup(config.save_config, {})

    def test_without_root_the_pc_is_asked_with_the_owners_choices(self):
        import tools
        config.save_config({"token": "ab" * 32, "pc_url": "http://192.168.1.9:5056",
                            "tools": {"debloat": {"groups": ["google"], "keep": "com.android.vending"}}})
        sent = []

        class Pc(FakePcLink):
            def request(self, method, path, payload=None):
                sent.append(payload)
                return {"online": True, "data": {"success": True, "message": "The PC is freezing the apps over USB."}}
        pclink.PC = Pc(None)
        self.assertIn("over USB", tools._debloat_action("apply", {}))
        self.assertEqual((sent[0]["action"], sent[0]["op"], sent[0]["options"]["groups"], sent[0]["keep"]),
                         ("tablet_debloat", "apply", ["google"], ["com.android.vending"]))
        pclink.PC = FakePcLink({"online": True, "error": "Connect the tablet to this PC with a USB cable"})
        with self.assertRaisesRegex(ActionError, "USB cable"):
            tools._debloat_action("restore", {})
        config.save_config({})
        with self.assertRaisesRegex(ActionError, "tablet debloat"):
            tools._debloat_action("apply", {})


class PcDownloadTests(unittest.TestCase):
    def setUp(self):
        self.data = b"the apk"
        self.headers = []
        test = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path == "/api/ping":
                    body = json.dumps({"app": "my-tablet-pc-agent", "time": __import__("time").time()}).encode()
                else:
                    test.headers.append(dict(self.headers))
                    body = test.data
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        config.save_config({"token": "ab" * 32, "pc_url": "http://127.0.0.1:%d" % self.server.server_address[1]})
        self.addCleanup(config.save_config, {})
        self.dest = os.path.join(scratch_dir(self), "app.apk")

    def test_the_file_is_kept_only_when_it_matches_and_the_request_is_signed(self):
        link = pclink.PcLink()
        link.download("/api/store/file/vlc?sdk=19", self.dest, hashlib.sha256(self.data).hexdigest())
        with open(self.dest, "rb") as fh:
            self.assertEqual(fh.read(), self.data)
        self.assertIn("X-Panel-Signature", self.headers[0])
        os.remove(self.dest)
        with self.assertRaises(ValueError):
            link.download("/api/store/file/vlc", self.dest, "0" * 64)
        self.assertFalse(os.path.exists(self.dest) or os.path.exists(self.dest + ".part"))

    def test_an_unpaired_tablet_cannot_download(self):
        config.save_config({})
        with self.assertRaises(OSError):
            pclink.PcLink().download("/api/store/file/vlc", self.dest, "0" * 64)


if __name__ == "__main__":
    unittest.main()
