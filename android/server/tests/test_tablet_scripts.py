#!/usr/bin/env python3
"""The root shell scripts that delete or rewrite things on a tablet, run against a fake one in a temp folder."""

import glob
import os
import re
import shutil
import stat
import subprocess
import tempfile
import unittest

import helpers

ROOT_SCRIPTS = os.path.join(helpers.APP, "sh")
HOOK = '(sleep 1; /system/bin/sh /data/local/linux/boot.sh) >/dev/null 2>&1 & # My Tablet Server Auto-Boot Hook'


class FakeTablet(unittest.TestCase):
    def setUp(self):
        self.base = tempfile.mkdtemp(prefix="fake-tablet-")
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.linux = self.path("data/local/linux")
        self.mounts = self.path("mounts")
        self.stage = self.path("data/local/tmp/stage")
        os.makedirs(os.path.join(self.linux, "data/precious"))
        os.makedirs(self.stage)
        os.makedirs(self.path("system/etc"))
        os.makedirs(self.path("system/bin"))
        os.makedirs(self.path("stub"))
        with open(self.mounts, "w"):
            pass
        for tool, body in (("mount", "exit 0\n"), ("umount", "exit 1\n"), ("sleep", "exit 0\n"), ("pkill", "exit 0\n")):
            stub = self.path("stub", tool)
            with open(stub, "w") as fh:
                fh.write("#!/bin/sh\n" + body)
            os.chmod(stub, os.stat(stub).st_mode | stat.S_IXUSR)

    def path(self, *parts):
        return os.path.join(self.base, *parts)

    def run_script(self, name, extra_env=None):
        """Runs a copy whose every absolute path points inside the fake tablet."""
        with open(os.path.join(ROOT_SCRIPTS, name), encoding="utf-8") as fh:
            text = fh.read()
        # Comments are dropped so that the check below only looks at commands
        text = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
        text = re.sub(r"^export PATH=.*$", f'export PATH="{self.path("stub")}:$PATH"', text, flags=re.M)
        text = text.replace("/proc/mounts", self.mounts).replace("/proc/[0-9]*", self.path("noproc/*"))
        text = re.sub(r"(?<![\w/])/data/local", self.path("data/local"), text)
        text = re.sub(r"(?<![\w/])/system", self.path("system"), text)
        leftovers = [line for line in text.splitlines() if re.search(r"(?<![\w/-])/(data|system)\b", line.replace(self.base, "FAKE"))]
        self.assertEqual(leftovers, [], "a command would touch the real system")
        copy = self.path("script.sh")
        with open(copy, "w", encoding="utf-8") as fh:
            fh.write(text)
        env = dict(os.environ, STAGE=self.stage, **(extra_env or {}))
        return subprocess.run(["sh", copy], capture_output=True, text=True, timeout=30, env=env)

    def mount_inside_linux(self):
        with open(self.mounts, "w") as fh:
            fh.write(f"/dev/block/data {self.linux}/data ext4 rw 0 0\n")


class UninstallTests(FakeTablet):
    def test_a_surviving_mount_stops_the_delete(self):
        self.mount_inside_linux()
        result = self.run_script("uninstall_tablet.sh")
        self.assertNotIn("TABLET_UNINSTALL_OK", result.stdout)
        self.assertIn("Nothing was deleted", result.stdout)
        self.assertTrue(os.path.isdir(os.path.join(self.linux, "data/precious")))

    def test_boot_hooks_go_even_when_the_delete_is_refused(self):
        # Otherwise the reboot we ask for would mount everything again, for ever
        hook = self.path("system/bin/ddexe")
        with open(hook, "w") as fh:
            fh.write(f"#!/system/bin/sh\n/system/xbin/daemonsu --auto-daemon &\n{HOOK}\nexit 0\n")
        self.mount_inside_linux()
        self.run_script("uninstall_tablet.sh")
        with open(hook) as fh:
            self.assertEqual(fh.read(), "#!/system/bin/sh\n/system/xbin/daemonsu --auto-daemon &\nexit 0\n")

    def test_clean_run_removes_our_files_and_keeps_the_rest(self):
        keep = self.path("data/local/tmp/someone-elses-file")
        with open(keep, "w"):
            pass
        for old in ("start_audio_bridge.sh", "audio_bridge.jar"):    # left by a version 2 install
            with open(self.path("data/local", old), "w"):
                pass
        result = self.run_script("uninstall_tablet.sh")
        self.assertIn("TABLET_UNINSTALL_OK", result.stdout)
        self.assertFalse(os.path.exists(self.linux))
        self.assertTrue(os.path.exists(keep))
        self.assertFalse(os.path.exists(self.stage))
        self.assertFalse(os.path.exists(self.path("data/local/start_audio_bridge.sh")))
        self.assertFalse(os.path.exists(self.path("data/local/audio_bridge.jar")))


class CleanSlateTests(FakeTablet):
    def test_a_surviving_mount_stops_the_wipe(self):
        self.mount_inside_linux()
        result = self.run_script("00_clean_slate.sh")
        self.assertNotIn("CLEAN_SLATE_OK", result.stdout)
        self.assertTrue(os.path.isdir(os.path.join(self.linux, "data/precious")))

    def test_clean_run_leaves_an_empty_install_folder_and_other_files_alone(self):
        keep = self.path("data/local/tmp/someone-elses-file")
        with open(keep, "w"):
            pass
        result = self.run_script("00_clean_slate.sh")
        self.assertIn("CLEAN_SLATE_OK", result.stdout)
        self.assertEqual(os.listdir(self.linux), [])
        self.assertTrue(os.path.exists(keep))


class SmallScriptTests(FakeTablet):
    def test_stop_without_linux_is_a_no_op(self):
        self.assertIn("LINUX_STOP_OK", self.run_script("stop_linux.sh").stdout)

    def test_legacy_cleanup_removes_the_version_2_starters(self):
        for rel in ("data/local/start_audio_bridge.sh", "data/local/audio_bridge.jar"):
            with open(self.path(rel), "w"):
                pass
        os.makedirs(self.path("data/local/linux/opt/tablet-panel"))
        with open(self.path("data/local/linux/opt/tablet-panel/start.sh"), "w"):
            pass
        result = self.run_script("legacy_cleanup.sh")
        self.assertIn("LEGACY_CLEANUP_OK", result.stdout)
        self.assertFalse(os.path.exists(self.path("data/local/start_audio_bridge.sh")))
        self.assertFalse(os.path.exists(self.path("data/local/linux/opt/tablet-panel/start.sh")))
        self.assertTrue(os.path.isdir(os.path.join(self.linux, "data/precious")))


class ScriptSanityTests(unittest.TestCase):
    def scripts(self):
        return sorted(glob.glob(os.path.join(ROOT_SCRIPTS, "*.sh")) + glob.glob(os.path.join(ROOT_SCRIPTS, "chroot-bin", "*")))

    def test_every_script_parses(self):
        for path in self.scripts():
            result = subprocess.run(["sh", "-n", path], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, f"{path}: {result.stderr}")

    def test_boot_script_no_longer_starts_the_panel_or_the_audio_bridge(self):
        with open(os.path.join(ROOT_SCRIPTS, "06_autoboot_hook.sh"), encoding="utf-8") as fh:
            text = fh.read()
        code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
        self.assertNotIn("start_audio_bridge", code)
        self.assertNotIn("tablet-panel", code)
        self.assertIn("jackpal.androidterm", code)          # the terminal launch stays
        self.assertNotIn("backlight/panel", code)           # no hard-coded backlight node

    def test_no_script_uses_the_old_staging_folder_or_audio_bridge_starter(self):
        for path in self.scripts():
            with open(path, encoding="utf-8") as fh:
                code = "\n".join(l for l in fh.read().splitlines() if not l.lstrip().startswith("#"))
            self.assertNotIn("/data/local/tmp/config", code, path)
            self.assertNotIn("app_process", code, path)


if __name__ == "__main__":
    unittest.main()
