import json
import os
import shutil
import stat
import tarfile
import tempfile
import unittest

import helpers
from helpers import FakeRunner
from mytablet import adb as adb_mod
from mytablet import config, installer


class FakeLink:
    kind = "usb"

    def __init__(self, health_after=2):
        self.calls = []
        self.health_calls = 0
        self.health_after = health_after

    def health(self):
        self.health_calls += 1
        return {"ok": True, "hermes": "0.22.5", "job_running": False} if self.health_calls > self.health_after else None

    def action(self, name, **args):
        self.calls.append((name, args))
        return {"success": True, "message": "ok"}

    def action_or_raise(self, name, **args):
        return self.action(name, **args)

    def wait_job(self, progress=None, sleep=None, **kw):
        self.calls.append(("wait_job", {}))


def make_repo(apk=True, rootfs=True):
    root = tempfile.mkdtemp(prefix="mytablet-repo-")
    for rel in ("android/store/runtime/busybox-armv7", "android/store/runtime/python-armv7.tar.gz",
                "android/store/runtime/numpy-armv7.tar.gz", "android/store/hermes/h.tar.gz",
                "android/server/server.py", "android/server/tests/test_x.py", "android/server/__pycache__/a.pyc",
                "android/server/features/f.py", "extras/screensavers/a.mp4"):
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(b"x")
    with open(os.path.join(root, "android/store/catalog.json"), "w") as handle:
        json.dump({"items": [{"id": "hermes", "version": "0.22.5"}]}, handle)
    if apk:
        open(os.path.join(root, "android/MyTabletServer.apk"), "wb").close()
    if rootfs:
        open(os.path.join(root, "android/store/runtime/alpine-minirootfs-3.24.2-armv7.tar.gz"), "wb").close()
    return root


class InstallerTests(helpers.ConfigDirCase):
    def setUp(self):
        super().setUp()
        self.root = make_repo()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.runner = FakeRunner({"T": {"app": False, "root": True}})
        self.adb = adb_mod.Adb(self.runner)
        self.asked = []
        self.lk = FakeLink()

    def installer(self, answers=True, **kw):
        def ask(question, default):
            self.asked.append(question)
            return answers
        args = dict(adb=self.adb, ask=ask, say=lambda t: None, sleep=lambda s: None, root=self.root,
                    pc_address=lambda towards: "192.168.1.9", zone=lambda: "Europe/Paris", pc_offset=lambda: 180,
                    link_factory=lambda serial: self.lk, ssh_key=lambda: "ssh-ed25519 AAAA test")
        args.update(kw)
        return installer.Installer(**args)

    def test_questions_are_asked_up_front_only(self):
        inst = self.installer()
        plan = inst.plan(installer.InstallOptions())
        self.assertEqual(len(self.asked), 2)          # Linux server? debloat?
        before = len(self.asked)
        inst.execute(plan)
        self.assertEqual(len(self.asked), before)

    def test_flags_answer_every_question(self):
        inst = self.installer()
        inst.plan(installer.InstallOptions(linux=False, debloat=False))
        self.assertEqual(self.asked, [])

    def test_payload_list(self):
        plan = self.installer().plan(installer.InstallOptions(yes=True))
        self.assertEqual(plan.payloads, ["busybox-armv7", "python-armv7.tar.gz", "numpy-armv7.tar.gz", "panel.tar.gz",
                                         "config.json", "hermes/", "rootfs.tar.gz", "Screensavers/"])
        plan = self.installer().plan(installer.InstallOptions(linux=False, hermes=False, debloat=False))
        self.assertNotIn("rootfs.tar.gz", plan.payloads)
        self.assertNotIn("hermes/", plan.payloads)

    def test_unrooted_tablet_is_offered_proot_linux_and_yes_means_no(self):
        self.runner.devices["T"]["root"] = False
        plan = self.installer(answers=False).plan(installer.InstallOptions(debloat=False))
        self.assertEqual(len(self.asked), 1)
        self.assertIn("without root", self.asked[0])
        self.assertFalse(plan.install_linux)
        plan = self.installer().plan(installer.InstallOptions(debloat=False))
        self.assertTrue(plan.install_linux)
        self.asked.clear()
        plan = self.installer().plan(installer.InstallOptions(yes=True, debloat=False))
        self.assertEqual(self.asked, [])
        self.assertFalse(plan.install_linux)          # optional: -y does not add 30 MB nobody asked for

    def test_yes_never_wipes_existing_linux_without_force(self):
        self.runner.devices["T"]["linux"] = True
        plan = self.installer().plan(installer.InstallOptions(yes=True))
        self.assertFalse(plan.install_linux)
        self.assertFalse(plan.wipe_linux)
        self.assertTrue(any("--force" in n for n in plan.notes))
        plan = self.installer().plan(installer.InstallOptions(yes=True, force=True))
        self.assertTrue(plan.wipe_linux and plan.install_linux)

    def test_update_asks_nothing_and_installs_no_linux(self):
        self.runner.devices["T"]["linux"] = True
        plan = self.installer().plan(installer.InstallOptions(update=True))
        self.assertEqual(self.asked, [])
        self.assertFalse(plan.install_linux or plan.debloat)
        self.assertNotIn("rootfs.tar.gz", plan.payloads)

    def test_a_missing_apk_is_an_error_not_a_fallback(self):
        os.remove(os.path.join(self.root, "android/MyTabletServer.apk"))
        with self.assertRaises(installer.InstallError) as caught:
            self.installer().plan(installer.InstallOptions(yes=True))
        self.assertIn("android/app/build.sh", str(caught.exception))

    def test_config_json_pairing_and_clock_offset(self):
        inst = self.installer()
        inst.execute(inst.plan(installer.InstallOptions(yes=True)))
        cfg = json.loads(self.runner.pushed[installer.DROP + "/config.json"])
        self.assertEqual(cfg["token"], config.token())
        self.assertEqual(cfg["pc_url"], "http://192.168.1.9:5056")
        self.assertNotIn("utc_offset_min", cfg)           # PC +0300 == tablet +0300
        self.runner.date_offset = "+0000"
        inst = self.installer()
        inst.execute(inst.plan(installer.InstallOptions(yes=True)))
        self.assertEqual(json.loads(self.runner.pushed[installer.DROP + "/config.json"])["utc_offset_min"], 180)

    def test_secret_staging_is_private_and_removed(self):
        made = []

        def tmp_factory():
            path = config.private_temp_dir()
            made.append(path)
            return path
        inst = self.installer(tmp_factory=tmp_factory)
        plan = inst.plan(installer.InstallOptions(yes=True))
        inst.execute(plan)
        self.assertFalse(os.path.exists(made[0]))
        if os.name != "nt":
            probe = config.private_temp_dir()
            self.addCleanup(shutil.rmtree, probe, True)
            self.assertEqual(stat.S_IMODE(os.stat(probe).st_mode), 0o700)
            cfg_file = os.path.join(probe, "c")
            config.write_private(cfg_file, "x")
            self.assertEqual(stat.S_IMODE(os.stat(cfg_file).st_mode), 0o600)

    def test_panel_archive_contents(self):
        dest = os.path.join(self.root, "p.tar.gz")
        names = installer.build_panel_archive(self.root, dest)
        self.assertIn("server.py", names)
        self.assertIn("features/f.py", names)
        self.assertIn("catalog.json", names)
        self.assertFalse(any("tests" in n or "pycache" in n or n.endswith(".pyc") for n in names))
        with tarfile.open(dest) as archive:
            self.assertEqual(sorted(archive.getnames()), sorted(names))

    def test_unpack_intent_repeated_and_remote_steps_in_order(self):
        self.lk = FakeLink(health_after=12)
        inst = self.installer()
        inst.execute(inst.plan(installer.InstallOptions(yes=True)))
        unpacks = [c for _, c in self.runner.shell_log if c == installer.UNPACK_COMMAND]
        self.assertEqual(len(unpacks), 2)
        names = [c[0] for c in self.lk.calls if c[0] != "wait_job"]
        self.assertEqual(names[:6], ["set_clock", "linux", "linux", "linux", "debloat", "open_panel"])
        ops = [c[1].get("op") for c in self.lk.calls if c[0] == "linux"]
        self.assertEqual(ops, ["install", "ssh_key", "harden"])

    def test_server_that_never_starts_is_an_error(self):
        self.lk = FakeLink(health_after=10 ** 6)
        inst = self.installer()
        plan = inst.plan(installer.InstallOptions(yes=True, wait_attempts=3))
        with self.assertRaisesRegex(installer.InstallError, "did not start"):
            inst.execute(plan)

    def test_summary_is_five_lines_plus_notes(self):
        inst = self.installer()
        lines = inst.execute(inst.plan(installer.InstallOptions(yes=True)))
        self.assertEqual(len([l for l in lines if not l.startswith("Note:")]), 5)

    def test_update_keeps_a_current_hermes(self):
        runner = self.runner

        class ServerStopsOnReinstall(FakeLink):
            def health(self):
                reinstalled = any(c[3:4] == ["install"] for c in runner.calls)
                return None if reinstalled else {"ok": True, "hermes": "0.22.5", "job_running": False}
        self.runner.devices["T"]["app"] = True
        self.lk = ServerStopsOnReinstall()
        inst = self.installer()
        plan = inst.plan(installer.InstallOptions(update=True, wait_attempts=1))
        try:
            inst.execute(plan)
        except installer.InstallError:
            pass                          # this fake server never comes back; only the pushes matter
        self.assertFalse([r for r in self.runner.pushed if "/hermes" in r])

    def test_slow_hermes_unpack_is_followed_not_installed_twice(self):
        class SlowHermes(FakeLink):
            def health(self):
                self.health_calls += 1
                done = any(name == "wait_job" for name, _ in self.calls)
                return {"ok": True, "hermes": "0.22.5" if done else None, "job_running": not done}
        lk = SlowHermes()
        inst = self.installer(link_factory=lambda serial: lk)
        line = inst._finish_hermes(lk, warnings := [])
        self.assertEqual(line, "Hermes 0.22.5")
        self.assertEqual(warnings, [])
        self.assertNotIn("store_install", [name for name, _ in lk.calls])
        self.assertIn("wait_job", [name for name, _ in lk.calls])

    def test_restore_script_lists_only_valid_package_names(self):
        script = installer.restore_script(["com.a.b", "x; rm -rf /"])
        self.assertIn("com.a.b", script)
        self.assertNotIn("rm -rf", script)
        names = installer.debloat_packages()
        self.assertGreater(len(names), 100)
        self.assertNotIn("com.android.providers.telephony", names)    # the SIM and network settings depend on it

    def test_offset_minutes(self):
        self.assertEqual(installer.offset_minutes("+0530"), 330)
        self.assertEqual(installer.offset_minutes("-0300"), -180)
        self.assertIsNone(installer.offset_minutes("junk"))


if __name__ == "__main__":
    unittest.main()
