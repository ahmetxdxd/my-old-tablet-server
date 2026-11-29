"""Freezing bloatware over adb (tablets without root) and leaving the store's apps on the tablet."""

import json
import os
import shutil
import unittest
from unittest import mock

import helpers
from helpers import FakeRunner
from mytablet import adb as adb_mod
from mytablet import debloat, installer, paths, store
from test_installer import FakeLink, make_repo


class ScriptedRunner(FakeRunner):
    """FakeRunner that answers `pm list packages ...` and `sh <script>` from tables."""

    def __init__(self, devices, lists, script_out=""):
        super().__init__(devices)
        self.lists = lists
        self.script_out = script_out

    def _shell(self, serial, command):
        if command.startswith("pm list packages"):
            self.shell_log.append((serial, command))
            flag = command[len("pm list packages"):].strip()
            return adb_mod.Result(0, "".join(f"package:{n}\n" for n in self.lists.get(flag, [])), "")
        if command == f"sh {debloat.REMOTE_SCRIPT}":
            self.shell_log.append((serial, command))
            return adb_mod.Result(0, self.script_out, "")
        return super()._shell(serial, command)


class AdbDebloatTests(helpers.ConfigDirCase):
    def setUp(self):
        super().setUp()
        self.listed = debloat.listed_packages()

    def test_the_list_is_the_tablets_own(self):
        self.assertGreater(len(self.listed), 150)
        self.assertNotIn("com.android.providers.telephony", self.listed)

    def test_apply_script_freezes_with_pm_block_or_disable_user_and_sets_the_speed_settings(self):
        script = debloat.apply_script(["com.example.a", "bad; reboot"])
        self.assertIn('pm block "$pkg"', script)
        self.assertIn('pm disable-user --user 0 "$pkg"', script)
        self.assertIn("settings put global animator_duration_scale 0.5", script)
        self.assertNotIn("reboot", script)

    def test_apply_touches_only_listed_apps_that_are_on_the_tablet_and_not_kept(self):
        present = [self.listed[0], self.listed[1], self.listed[2], "com.example.mine"]
        runner = ScriptedRunner({"T": {}}, {"": present},
                                f"FROZE {self.listed[0]}\nKEPT {self.listed[1]}\nDEBLOAT_OK\n")
        scripts = []
        real = debloat._run_script
        with mock.patch.object(debloat, "_run_script", lambda a, s, text, t: scripts.append(text) or real(a, s, text, t)):
            text = debloat.apply(adb_mod.Adb(runner), "T", keep={self.listed[2]}, say=lambda t: None)
        script = scripts[0]
        self.assertIn(self.listed[0], script)
        self.assertIn(self.listed[1], script)
        self.assertNotIn(self.listed[2], script)         # kept by the owner
        self.assertNotIn("com.example.mine", script)    # not on the list
        self.assertIn("Froze 1 apps", text)
        self.assertIn("refused 1", text)
        self.assertIn(self.listed[2], scripts[1])        # the kept app is switched back on
        self.assertNotIn(self.listed[0], scripts[1].split("for pkg in", 1)[1].split(";", 1)[0])

    def test_groups_and_options_choose_what_is_frozen_and_the_settings(self):
        groups = debloat.groups()
        ids = [g["id"] for g in groups]
        self.assertEqual(ids, ["google", "thirdparty", "vendor", "cloud", "decor", "phone", "stock", "printing",
                               "apps", "background", "launcher"])
        self.assertEqual(sum(len(g["packages"]) for g in groups), len(self.listed))
        google = next(g for g in groups if g["id"] == "google")["packages"]
        self.assertEqual(debloat.listed_packages(["google"]), google)
        self.assertIn("com.android.vending", google)
        opts = debloat.clean_options({"groups": ["google", "nope"], "animations": "off", "stay_awake": False,
                                      "screen_timeout": "bogus", "wifi_on": "yes"})
        self.assertEqual((opts["groups"], opts["animations"], opts["screen_timeout"], opts["wifi_on"]),
                         (["google"], "off", "10 min", True))
        script = debloat.apply_script([], opts)
        self.assertIn("settings put global window_animation_scale 0 ", script)
        self.assertIn("svc power stayon false", script)
        self.assertNotIn("for pkg", script)
        self.assertEqual(debloat.clean_options({})["groups"], ids[:8])     # the last three are opt-in

    def test_the_tablet_tool_offers_exactly_the_groups_of_the_list(self):
        tools = json.load(open(paths.repo_path("android", "server", "panel", "tools.json"), encoding="utf-8"))
        tool = next(t for t in tools["tools"] if t["id"] == "debloat")
        field = next(f for f in tool["fields"] if f["key"] == "groups")
        self.assertEqual(field["values"], [g["id"] for g in debloat.groups()])
        self.assertEqual(set(field["labels"]), set(field["values"]))
        self.assertEqual({a["id"] for a in tool["actions"]}, {"apply", "speed", "clean", "restore", "home_on", "home_off"})

    def test_the_launcher_is_frozen_only_when_the_panel_is_the_home_screen(self):
        pkg = "com.android.launcher"
        for home in (False, True):
            runner = ScriptedRunner({"T": {}}, {"": [pkg]}, f"FROZE {pkg}\nDEBLOAT_OK\nRESTORE_OK\n")
            scripts = []
            real = debloat._run_script
            with mock.patch.object(debloat, "_run_script", lambda a, s, text, t: scripts.append(text) or real(a, s, text, t)):
                text = debloat.apply(adb_mod.Adb(runner), "T", say=lambda t: None, options={"groups": ["launcher"]}, home=home)
            self.assertEqual(f"for pkg in {pkg};" in scripts[0], home)
            self.assertEqual("The launcher stays" in text, not home)
        self.assertIn("wifi_scan_always_enabled 0", debloat.apply_script([], debloat.clean_options({"no_scan": True})))

    def test_an_unfinished_run_is_an_error(self):
        runner = ScriptedRunner({"T": {}}, {"": [self.listed[0]]}, "Killed\n")
        with self.assertRaises(RuntimeError):
            debloat.apply(adb_mod.Adb(runner), "T", say=lambda t: None)

    def test_frozen_counts_hidden_and_disabled_listed_apps(self):
        runner = ScriptedRunner({"T": {}}, {"-u": self.listed[:3] + ["com.example.mine"], "": [self.listed[2]],
                                            "-d": [self.listed[4]]})
        self.assertEqual(debloat.frozen(adb_mod.Adb(runner), "T"), sorted([self.listed[0], self.listed[1], self.listed[4]]))

    @unittest.skipUnless(shutil.which("sh") and os.name != "nt", "needs a POSIX shell")
    def test_restore_unblocks_only_hidden_apps_and_enables_only_disabled_ones(self):
        import subprocess
        import tempfile
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        fake_pm = os.path.join(tmp, "pm")
        with open(fake_pm, "w") as handle:
            handle.write('#!/bin/sh\ncase "$*" in\n'
                         '  "list packages -u") printf "package:a.gsf\\npackage:a.gsf.login\\npackage:a.off\\n" ;;\n'
                         '  "list packages") printf "package:a.gsf.login\\npackage:a.off\\n" ;;\n'
                         '  "list packages -d") printf "package:a.off\\n" ;;\n'
                         '  *) echo "$*" >> "$LOG" ;;\nesac\n')
        os.chmod(fake_pm, 0o755)
        log = os.path.join(tmp, "log")
        out = subprocess.run(["sh", "-c", debloat.restore_script(["a.gsf", "a.gsf.login", "a.off", "a.gone"])],
                             env=dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"], LOG=log),
                             capture_output=True, text=True).stdout
        self.assertIn("RESTORE_OK", out)
        with open(log) as handle:
            calls = handle.read().split("\n")
        self.assertEqual([c for c in calls if c], ["unblock a.gsf", "unhide a.gsf", "enable a.off"])

    def test_restore_also_finds_apps_hidden_by_pm_block(self):
        self.assertIn("pm list packages -u", debloat.restore_script(["com.example.a"]))
        self.assertIn("pm list packages -u", installer.restore_script(["com.example.a"]))


class InstallerDebloatTests(helpers.ConfigDirCase):
    def setUp(self):
        super().setUp()
        self.root = make_repo()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.lk = FakeLink()

    def run_install(self, rooted):
        runner = ScriptedRunner({"T": {"app": False, "root": rooted}}, {"": [debloat.listed_packages()[0]]}, "DEBLOAT_OK\n")
        inst = installer.Installer(adb=adb_mod.Adb(runner), ask=lambda q, d: True, say=lambda t: None, sleep=lambda s: None,
                                   root=self.root, pc_address=lambda towards: "192.168.1.9", zone=lambda: "Europe/Paris",
                                   pc_offset=lambda: 180, link_factory=lambda serial: self.lk, ssh_key=lambda: None)
        inst.execute(inst.plan(installer.InstallOptions(yes=True, linux=False)))
        return runner

    def test_without_root_the_pc_freezes_the_apps_over_adb(self):
        runner = self.run_install(rooted=False)
        self.assertIn(debloat.REMOTE_SCRIPT, runner.pushed)
        self.assertNotIn("debloat", [name for name, _ in self.lk.calls])

    def test_with_root_the_tablet_does_it(self):
        runner = self.run_install(rooted=True)
        self.assertNotIn(debloat.REMOTE_SCRIPT, runner.pushed)
        self.assertIn("debloat", [name for name, _ in self.lk.calls])


class StoreAppsTests(helpers.ConfigDirCase):
    def setUp(self):
        super().setUp()
        self.root = make_repo()
        self.addCleanup(shutil.rmtree, self.root, True)
        catalog = os.path.join(self.root, "android", "store", "catalog.json")
        with open(catalog) as handle:
            data = json.load(handle)
        data["items"] = [i for i in data["items"] if i.get("kind") != "apk"] + [
            {"id": "radio", "name": "Radio", "kind": "apk", "source": "web", "helper": True,
             "files": [{"path": "radio.apk", "url": "https://example.org/radio.apk", "sha256": "c" * 64, "size": 5}]},
        ]
        with open(catalog, "w") as handle:
            json.dump(data, handle)
        fetched = os.path.join(self.root, "download.apk")

        def fetch(url, sha256, say=None):
            open(fetched, "wb").close()
            return fetched
        patcher = mock.patch.object(store.fdroid, "fetch_apk", side_effect=fetch)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_only_the_helper_apps_are_copied(self):
        self.assertEqual([name for _, name, _ in store.apps_to_copy(self.root)], ["radio.apk"])

    def test_sync_downloads_the_helper_apps_and_skips_the_ones_the_tablet_has(self):
        runner = FakeRunner({"T": {}})
        self.assertEqual(store.sync_apps(adb_mod.Adb(runner), "T", root=self.root, say=lambda t: None), 1)
        self.assertIn(store.APPS_DIR + "/radio.apk", runner.pushed)

        class HasIt(FakeRunner):
            def _shell(self, serial, command):
                if command.startswith("ls -l"):
                    return adb_mod.Result(0, "-rw-rw-r-- root sdcard_rw 5 2026-11-28 12:00 radio.apk\n", "")
                return super()._shell(serial, command)
        runner = HasIt({"T": {}})
        self.assertEqual(store.sync_apps(adb_mod.Adb(runner), "T", root=self.root, say=lambda t: None), 0)
        self.assertEqual(runner.pushed, {})

    def test_sync_skips_what_it_cannot_download(self):
        runner = FakeRunner({"T": {}})
        with mock.patch.object(store.fdroid, "fetch_apk", side_effect=store.fdroid.FdroidError("offline")):
            self.assertEqual(store.sync_apps(adb_mod.Adb(runner), "T", root=self.root, say=lambda t: None), 0)
        self.assertEqual(runner.pushed, {})

    def test_install_copies_the_apps_only_when_asked(self):
        runner = FakeRunner({"T": {"app": False, "root": True}})
        inst = installer.Installer(adb=adb_mod.Adb(runner), ask=lambda q, d: False, say=lambda t: None,
                                   sleep=lambda s: None, root=self.root, pc_address=lambda towards: "192.168.1.9",
                                   zone=lambda: "Europe/Paris", pc_offset=lambda: 180, link_factory=lambda serial: FakeLink(),
                                   ssh_key=lambda: None)
        plan = inst.plan(installer.InstallOptions(yes=True, linux=False, debloat=False))
        self.assertNotIn("apps/", plan.payloads)          # apps are fetched when someone installs them
        inst.execute(plan)
        self.assertNotIn(store.APPS_DIR + "/radio.apk", runner.pushed)
        plan = inst.plan(installer.InstallOptions(yes=True, linux=False, debloat=False, apps=True))
        self.assertIn("apps/", plan.payloads)
        inst.execute(plan)
        self.assertIn(store.APPS_DIR + "/radio.apk", runner.pushed)

    def test_the_cli_list_marks_what_the_tablet_reports(self):
        items = {i["id"]: i for i in store.listing(installed_packages={"org.videolan.vlc"},
                                                   tablet_installed={"hermes": "0.22.5", "numpy": None})}
        self.assertTrue(items["hermes"]["installed"])
        self.assertFalse(items["numpy"]["installed"])


if __name__ == "__main__":
    unittest.main()
