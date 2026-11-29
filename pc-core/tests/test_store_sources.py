"""The store's sources: apps on the PC, F-Droid (searched, version picked for the tablet, checksum checked),
and the PC agent handing APKs to the tablet over Wi-Fi."""

import hashlib
import io
import json
import os
import re
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

import helpers
from mytablet import agent, fdroid, panel_auth, paths, store


def version(code, min_sdk, abis=(), name=None, apk=None, sha="a" * 64, size=10):
    return {"versionCode": code, "versionName": name or f"v{code}", "minSdkVersion": str(min_sdk), "nativecode": list(abis),
            "apkName": apk or f"app_{code}.apk", "hash": sha, "hashType": "sha256", "size": size}


INDEX_REPO = {
    "apps": [{"packageName": "org.example.radio", "localized": {"en-US": {"name": "Radio", "summary": "Internet radio"}},
              "license": "GPL-3.0", "categories": ["Multimedia"], "lastUpdated": 1700000000000},
             {"packageName": "org.example.new", "name": "Shiny", "summary": "Needs Android 15", "categories": ["Games"]}],
    "packages": {"org.example.radio": [version(40, 24), version(30, 21)],
                 "org.example.new": [version(5, 35)]},
}
INDEX_ARCHIVE = {
    "apps": [{"packageName": "org.example.radio", "name": "Radio"},
             {"packageName": "org.example.radiotools", "name": "Radio Tools", "summary": "Antennas", "categories": ["Science & Education"]}],
    "packages": {"org.example.radio": [version(20, 19, ("armeabi-v7a", "x86")), version(19, 19), version(10, 14, ("x86",)),
                                       version(9, 9, name="old"), version(8, 9)],
                 "org.example.radiotools": [version(3, 16)]},
}


def compact():
    return fdroid.compact([("https://f-droid.org/archive/", INDEX_ARCHIVE), ("https://f-droid.org/repo/", INDEX_REPO)])


class FdroidIndexTests(unittest.TestCase):
    def test_versions_for_new_android_are_dropped_and_only_the_newest_of_each_kind_is_kept(self):
        apps = compact()
        self.assertNotIn("org.example.new", apps)                       # needs Android 15
        codes = [v["code"] for v in apps["org.example.radio"]["versions"]]
        self.assertEqual(codes, [40, 30, 20, 19, 10, 9])                # 40 (API 24) is for newer tablets; 8 is older than 9
        self.assertEqual(fdroid.resolve("org.example.radio", apps, sdk=24)["version_code"], 40)
        self.assertEqual(apps["org.example.radio"]["name"], "Radio")    # from localized en-US
        self.assertEqual(apps["org.example.radio"]["summary"], "Internet radio")

    def test_the_newest_version_the_tablet_can_run_is_picked(self):
        apps = compact()
        kitkat = fdroid.resolve("fdroid:org.example.radio", apps, sdk=19)
        self.assertEqual((kitkat["version_code"], kitkat["url"]), (20, "https://f-droid.org/archive/app_20.apk"))
        self.assertEqual(fdroid.resolve("org.example.radio", apps, sdk=21)["version_code"], 30)
        self.assertEqual(fdroid.resolve("org.example.radio", apps, sdk=19, abis=("arm64-v8a",))["version_code"], 19)
        with self.assertRaises(fdroid.FdroidError):
            fdroid.resolve("org.example.radio", apps, sdk=8)
        with self.assertRaises(fdroid.FdroidError):
            fdroid.resolve("org.example.missing", apps)

    def test_search_puts_name_matches_first_and_skips_what_does_not_run(self):
        apps = compact()
        found = fdroid.search("radio", apps, sdk=19)
        self.assertEqual([r["id"] for r in found], ["fdroid:org.example.radio", "fdroid:org.example.radiotools"])
        self.assertEqual(found[0]["category"], "Media")
        self.assertEqual(fdroid.search("radio", apps, sdk=12)[0]["version"], "old")
        self.assertEqual(fdroid.search("", apps), [])

    def test_a_download_that_does_not_match_the_checksum_is_thrown_away(self):
        with helpers_config() as cfg:
            data = b"apk bytes"
            with mock.patch("urllib.request.urlopen", return_value=io.BytesIO(data)):
                with self.assertRaises(fdroid.FdroidError):
                    fdroid.fetch_apk("https://f-droid.org/repo/a.apk", "0" * 64)
                self.assertEqual(os.listdir(os.path.join(cfg, "cache", "apks")), [])
            good = hashlib.sha256(data).hexdigest()
            with mock.patch("urllib.request.urlopen", return_value=io.BytesIO(data)):
                path = fdroid.fetch_apk("https://f-droid.org/repo/a.apk", good)
            with open(path, "rb") as handle:
                self.assertEqual(handle.read(), data)
        with self.assertRaises(fdroid.FdroidError):
            fdroid.fetch_apk("http://example.com/a.apk", good)


class helpers_config:
    """A private config dir for tests that are not ConfigDirCase."""

    def __enter__(self):
        import tempfile
        self.saved = os.environ.get("TABLET_CONFIG_DIR")
        self.root = tempfile.mkdtemp()
        os.environ["TABLET_CONFIG_DIR"] = self.root
        return self.root

    def __exit__(self, *exc):
        import shutil
        shutil.rmtree(self.root, ignore_errors=True)
        if self.saved is None:
            os.environ.pop("TABLET_CONFIG_DIR", None)
        else:
            os.environ["TABLET_CONFIG_DIR"] = self.saved


class CatalogTests(unittest.TestCase):
    def test_every_app_has_a_source_an_icon_and_a_checksum_and_nothing_comes_from_mirrors(self):
        items = store.load_catalog()["items"]
        self.assertNotIn("archive.org", json.dumps(items))
        apps = [i for i in items if i["kind"] == "apk"]
        self.assertGreater(len([i for i in apps if i["source"] == "fdroid"]), 20)
        for item in apps:
            entry = item["files"][0]
            self.assertIn(item["source"], ("fdroid", "web"), item["id"])
            self.assertTrue(item.get("icon"), item["id"])
            self.assertRegex(entry.get("sha256", ""), r"^[0-9a-f]{64}$", item["id"])
            if item["source"] == "fdroid":
                self.assertRegex(entry["url"], r"^https://f-droid\.org/(repo|archive)/[\w.]+\.apk$", item["id"])
                self.assertLessEqual(item["min_sdk"], 19, item["id"])
            else:
                self.assertRegex(entry["url"], r"^https://(get\.videolan\.org|github\.com/[\w-]+/[\w-]+/releases/download)/",
                                 item["id"])

    def test_the_repository_carries_no_third_party_apks(self):
        for item in store.load_catalog()["items"]:
            if item["kind"] == "apk":
                self.assertFalse(os.path.exists(store.package_file(item["files"][0])), item["id"])

    def test_emoji_icons_are_old_enough_for_android_4(self):
        for item in store.load_catalog()["items"]:
            for ch in item.get("icon", ""):
                self.assertTrue(unicode6_emoji(ch), (item["id"], hex(ord(ch))))


# The pictographs of Unicode 6.0 (Android 4.4's emoji font); 6.1 and later ones show as empty boxes there
UNICODE6 = ((0x1F004, 0x1F004), (0x1F0CF, 0x1F0CF), (0x1F170, 0x1F251), (0x1F300, 0x1F320), (0x1F330, 0x1F335), (0x1F337, 0x1F37C), (0x1F380, 0x1F393), (0x1F3A0, 0x1F3C4),
            (0x1F3C6, 0x1F3CA), (0x1F3E0, 0x1F3F0), (0x1F400, 0x1F43E), (0x1F440, 0x1F440), (0x1F442, 0x1F4F7),
            (0x1F4F9, 0x1F4FC), (0x1F500, 0x1F53D), (0x1F550, 0x1F567), (0x1F5FB, 0x1F5FF), (0x1F601, 0x1F606),
            (0x1F609, 0x1F60D), (0x1F60F, 0x1F610), (0x1F612, 0x1F614), (0x1F616, 0x1F616), (0x1F618, 0x1F618),
            (0x1F61A, 0x1F61A), (0x1F61C, 0x1F61E), (0x1F620, 0x1F625), (0x1F628, 0x1F62B), (0x1F62D, 0x1F62D),
            (0x1F630, 0x1F633), (0x1F635, 0x1F640), (0x1F645, 0x1F64F), (0x1F680, 0x1F6C5))


def unicode6_emoji(ch):
    code = ord(ch)
    if code < 0x1F000:
        return code < 0x2B56 or code == 0xFE0F or 0x3030 <= code <= 0x3299
    return any(a <= code <= b for a, b in UNICODE6)


class PcStoreTests(helpers.ConfigDirCase):
    def test_an_open_source_app_is_downloaded_and_the_download_is_deleted_after_the_install(self):
        path = fdroid.apk_path(store.find_item("skytube")["files"][0]["sha256"])

        def fetch(url, sha256, say=None):
            self.assertTrue(url.startswith("https://github.com/SkyTubeTeam/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, "wb").close()
            return path
        adb = mock.Mock()
        adb.shell.return_value.out = "19 armeabi-v7a armeabi"
        adb.install.return_value = (True, "")
        with mock.patch.object(fdroid, "fetch_apk", side_effect=fetch):
            store.install_apk(adb, "T", "skytube", say=lambda t: None)
        self.assertEqual(adb.install.call_args[0], ("T", path))
        self.assertFalse(os.path.exists(path))

    def test_the_games_of_the_game_command_are_in_the_catalog(self):
        from mytablet import actions
        for game in actions.GAMES:
            self.assertEqual(store.find_item(game)["category"], "Games")

    def test_old_downloads_are_dropped_from_the_cache(self):
        old, new = fdroid.apk_path("0" * 64), fdroid.apk_path("1" * 64)
        os.makedirs(os.path.dirname(old), exist_ok=True)
        for path in (old, new):
            open(path, "wb").close()
        os.utime(old, (0, 0))
        self.assertEqual(fdroid.fetch_apk("https://f-droid.org/repo/a.apk", "1" * 64), new)
        self.assertFalse(os.path.exists(old))

    def test_fdroid_ids_become_items_with_the_version_for_the_tablet(self):
        with mock.patch.object(fdroid, "load", return_value=compact()):
            item = store.find_any("fdroid:org.example.radio", sdk=19)
        self.assertEqual((item["source"], item["version"], item["files"][0]["sha256"]), ("fdroid", "v20", "a" * 64))
        with mock.patch.object(fdroid, "load", return_value=compact()), self.assertRaises(store.StoreError):
            store.find_any("fdroid:org.example.new")

    def test_ids_are_validated(self):
        from mytablet import actions
        for good in ("vlc", "2048", "fdroid:org.example.radio"):
            self.assertEqual(actions.v_store_item(good), good)
        for bad in ("fdroid:../x", "VLC;rm", "fdroid:", "a" * 40):
            with self.assertRaises(actions.ValidationError):
                actions.v_store_item(bad)


class AgentStoreTests(helpers.ConfigDirCase):
    def setUp(self):
        super().setUp()
        self.token = agent.load_token()
        agent.LIMITER.fails.clear()
        self.server = agent.make_server("127.0.0.1", 0)
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def get(self, path, signed=True):
        headers = panel_auth.sign(self.token, "GET", path, b"") if signed else {}
        req = urllib.request.Request(self.base + path, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.status, resp.read(), resp.headers
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, exc.read(), exc.headers

    def test_the_tablet_gets_an_app_file_from_the_pc_with_its_checksum(self):
        item = store.find_item("terminal")
        status, data, headers = self.get("/api/store/file/terminal?sdk=19")
        self.assertEqual(status, 200)
        self.assertEqual(hashlib.sha256(data).hexdigest(), item["files"][0]["sha256"])
        self.assertEqual(headers["X-Sha256"], item["files"][0]["sha256"])

    def test_store_endpoints_need_a_signature_and_say_why_a_file_is_missing(self):
        self.assertEqual(self.get("/api/store/file/terminal", signed=False)[0], 401)
        self.assertEqual(self.get("/api/store/search?q=radio", signed=False)[0], 401)
        status, data, _ = self.get("/api/store/file/nosuchapp")
        self.assertEqual(status, 404)
        self.assertIn("No store item", json.loads(data)["error"])
        self.assertEqual(self.get("/api/store/file/../../etc/passwd")[0], 404)

    def test_the_tablet_can_ask_for_a_debloat_only_with_a_usb_cable(self):
        with mock.patch("mytablet.adb.resolve_serial", side_effect=__import__("mytablet.adb").adb.AdbError("none")):
            with self.assertRaisesRegex(agent.ActionError, "USB cable"):
                agent.act_tablet_debloat({"op": "apply"})
        with self.assertRaises(agent.ActionError):
            agent.act_tablet_debloat({"op": "rm -rf"})
        done = threading.Event()
        calls = []
        with mock.patch("mytablet.adb.resolve_serial", return_value="T"), \
                mock.patch("mytablet.debloat.speed", side_effect=lambda adb, serial, opts: calls.append(opts) or "Applied."), \
                mock.patch("mytablet.link.remote_action", side_effect=lambda *a, **k: calls.append(k) or done.set()):
            ok, text = agent.act_tablet_debloat({"op": "speed", "options": {"animations": "off"}})
            self.assertTrue(ok and done.wait(5))
        self.assertEqual(calls[0]["animations"], "off")
        self.assertEqual((calls[1]["kind"], calls[1]["message"]), ("notify", "Applied."))

    def test_search_answers_with_versions_for_the_tablets_android(self):
        with mock.patch.object(fdroid, "load", return_value=compact()):
            status, data, _ = self.get("/api/store/search?q=radio&sdk=21")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data)["items"][0]["version_code"], 30)


if __name__ == "__main__":
    unittest.main()
