"""Linux without root (proot): setting up the root filesystem, packages, SSH, and running commands."""

import io
import json
import os
import shutil
import tarfile
import unittest
from unittest import mock

import helpers
from helpers import install_fakes

import config
import linux
import store
import userland
from common import ActionError

KEY = "ssh-ed25519 " + "A" * 68 + " me@pc"


def make_rootfs_tarball(path):
    """A tiny stand-in for the Alpine minirootfs."""
    with tarfile.open(path, "w:gz") as tar:
        for name, text in (("bin/busybox", "#!/bin/sh\n"), ("etc/passwd", "root:x:0:0:root:/root:/bin/sh\n"),
                           ("etc/group", "root:x:0:root\n"), ("etc/alpine-release", "3.24.2\n")):
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o755
            tar.addfile(info, io.BytesIO(data))
        for folder in ("etc/ssh", "root", "usr/sbin"):
            info = tarfile.TarInfo(folder)
            info.type, info.mode = tarfile.DIRTYPE, 0o755
            tar.addfile(info)


class FakeProot:
    """Records what would run inside; `apk add` drops the binaries the real packages would."""

    def __init__(self):
        self.calls, self.fail = [], {}

    def __call__(self, argv, **kwargs):
        inner = argv[argv.index("TMPDIR=/tmp") + 1:]
        self.calls.append(inner)
        code = 0
        if inner[:2] == ["/sbin/apk", "add"]:
            code = self.fail.get("apk", 0)
            if not code:
                for name in ("usr/sbin/sshd", "bin/bash"):
                    with open(userland.guest(*name.split("/")), "w") as fh:
                        fh.write("binary")
        return mock.Mock(returncode=code, stdout=b"apk said no" if code else b"")


class UserlandTests(unittest.TestCase):
    def setUp(self):
        install_fakes(self, with_root=False)
        shutil.rmtree(userland.base(), ignore_errors=True)
        shutil.rmtree(config.DROP_DIR, ignore_errors=True)
        os.makedirs(config.DROP_DIR)
        self.addCleanup(config.save_config, {})
        make_rootfs_tarball(os.path.join(config.DROP_DIR, "rootfs.tar.gz"))
        with open(os.path.join(config.DROP_DIR, "proot-armv7"), "wb") as fh:
            fh.write(b"\x7fELF proot")
        catalog = {"version": 2, "ref": "main", "items": [{"id": "rootfs", "kind": "rootfs", "files": [
            {"path": "android/store/runtime/rootfs.tar.gz",
             "sha256": store.sha256_of(os.path.join(config.DROP_DIR, "rootfs.tar.gz"))},
            {"path": "android/store/runtime/proot-armv7",
             "sha256": store.sha256_of(os.path.join(config.DROP_DIR, "proot-armv7"))}]}]}
        patcher = mock.patch.object(store, "load_catalog", return_value=catalog)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.proot = FakeProot()
        for target, value in ((userland.subprocess, "run"),):
            p = mock.patch.object(target, value, side_effect=self.proot)
            p.start()
            self.addCleanup(p.stop)
        self.started = []
        p = mock.patch.object(userland, "start", side_effect=lambda: (self.started.append(1) or (True, "started")))
        p.start()
        self.addCleanup(p.stop)

    def install(self, key=""):
        return userland.install(lambda text: None, key)

    def test_a_fresh_install_sets_up_dns_groups_ssh_and_the_key(self):
        message = self.install(KEY)
        self.assertIn("key-only SSH", message)
        self.assertTrue(userland.installed() and userland.has_sshd())
        with open(userland.guest("etc", "resolv.conf")) as fh:
            self.assertIn("nameserver 1.1.1.1", fh.read())
        with open(userland.guest("etc", "group")) as fh:
            groups = fh.read()
        for gid in os.getgroups():
            self.assertIn(f":{gid}:", groups)
        with open(userland.guest("etc", "ssh", "sshd_config")) as fh:
            sshd = fh.read()
        self.assertIn("Port 8022", sshd)
        self.assertIn("PasswordAuthentication no", sshd)
        with open(userland.guest("root", ".ssh", "authorized_keys")) as fh:
            self.assertEqual(fh.read(), KEY + "\n")
        self.assertIn(["/usr/bin/ssh-keygen", "-A"], self.proot.calls)
        self.assertEqual(self.started, [1])
        self.assertTrue(config.load_config()["linux_autostart"])
        with self.assertRaisesRegex(ActionError, "already installed"):
            self.install()

    def test_packages_the_pc_dropped_are_installed_without_network_and_then_removed(self):
        folder = os.path.join(config.DROP_DIR, userland.PACKAGE_DROP)
        os.makedirs(folder)
        for name in ("musl-1.apk", "openssh-server-10.apk"):
            open(os.path.join(folder, name), "w").close()
        self.install(KEY)
        apk = next(c for c in self.proot.calls if c[:2] == ["/sbin/apk", "add"])
        self.assertIn("--no-network", apk)
        self.assertEqual(apk[-2:], ["/tmp/packages/musl-1.apk", "/tmp/packages/openssh-server-10.apk"])
        self.assertFalse(os.path.exists(folder))

    def test_without_packages_the_tablet_downloads_them_and_a_failure_can_be_retried(self):
        self.proot.fail["apk"] = 1
        with self.assertRaisesRegex(ActionError, "tablet linux install"):
            self.install()
        apk = next(c for c in self.proot.calls if c[:2] == ["/sbin/apk", "add"])
        self.assertNotIn("--no-network", apk)
        self.assertIn("openssh-server", apk)
        self.assertTrue(userland.installed() and not userland.has_sshd())
        self.proot.fail.clear()
        self.install()                       # carries on from the packages, no second unpack
        self.assertTrue(userland.has_sshd())

    def test_without_a_key_a_password_is_set_and_shown_until_a_key_arrives(self):
        self.install()
        password = userland.info()["password"]
        self.assertTrue(password)
        self.assertTrue(any("chpasswd" in " ".join(c) for c in self.proot.calls))
        with open(userland.guest("etc", "ssh", "sshd_config")) as fh:
            self.assertIn("PasswordAuthentication yes", fh.read())
        ok, message = linux.add_key_and_harden(KEY)
        self.assertTrue(ok, message)
        self.assertEqual(userland.info()["password"], "")
        with open(userland.guest("etc", "ssh", "sshd_config")) as fh:
            self.assertIn("PasswordAuthentication no", fh.read())

    def test_commands_run_inside_with_a_clean_environment(self):
        self.install(KEY)
        argv = userland.command(["uname", "-a"])
        self.assertEqual(argv[:5], [userland.proot_path(), "-0", "-r", userland.rootfs(), "-w"])
        self.assertIn("/proc/self/fd:/dev/fd", argv)
        inner = argv[argv.index("/usr/bin/env"):]
        self.assertEqual(inner[1], "-i")
        self.assertIn("PATH=" + userland.GUEST_PATH, inner)
        self.assertEqual(userland.host_env()["PROOT_TMP_DIR"], userland.tmp_dir())
        ok, _out = linux.run_in_chroot(["ls"], 10)
        self.assertTrue(ok)
        self.assertEqual(self.proot.calls[-1], ["ls"])

    def test_a_low_port_falls_back_and_removal_clears_everything(self):
        self.install(KEY)
        config.save_config(dict(config.load_config(), tools={"linux": {"ssh_port": 22}}))
        self.assertEqual(userland.port(), userland.DEFAULT_PORT)
        os.chmod(userland.guest("etc"), 0o555)            # packages leave read-only folders behind
        self.assertEqual(userland.uninstall(), "Linux removed.")
        self.assertEqual(os.listdir(userland.base()), [])
        self.assertFalse(config.load_config()["linux_autostart"])

    def test_a_server_started_under_the_folders_other_name_is_still_ours(self):
        self.install(KEY)
        other = os.path.join(helpers.scratch_dir(self), "user0")
        os.symlink(userland.base(), other)                # /data/user/0/... and /data/data/... on Android
        self.assertTrue(userland._is_our_proot(os.fsencode(os.path.join(other, "proot"))))
        self.assertFalse(userland._is_our_proot(b"/system/bin/proot"))

    def test_the_catalog_lists_proot_next_to_the_root_filesystem(self):
        here = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(here, "..", "..", "store", "catalog.json"), encoding="utf-8") as fh:
            item = next(i for i in json.load(fh)["items"] if i["id"] == "rootfs")
        paths = [f["path"] for f in item["files"]]
        self.assertEqual(paths[1], "android/store/runtime/proot-armv7")
        repo = os.path.join(here, "..", "..", "..")
        self.assertEqual(store.sha256_of(os.path.join(repo, paths[1])), item["files"][1]["sha256"])


if __name__ == "__main__":
    unittest.main()
