"""The tablet's Linux from the PC side: Alpine's index, dependencies, checked downloads, USB staging."""

import base64
import gzip
import hashlib
import os
import shutil
import tempfile
import unittest
from unittest import mock

import helpers
from mytablet import alpine, linuxenv

INDEX = """C:Q1AAA=
P:openssh-server
V:10.3-r2
S:500
D:openssh-server-common so:libcrypto.so.3 /bin/sh

C:Q1BBB=
P:openssh-server-common
V:10.3-r2
D:

C:Q1CCC=
P:libcrypto3
V:3.5-r1
p:so:libcrypto.so.3=3

C:Q1DDD=
P:busybox-binsh
V:1.37-r31
k:100
p:/bin/sh cmd:sh=1.37

C:Q1EEE=
P:dash-binsh
V:0.5-r1
k:60
p:/bin/sh

C:Q1FFF=
P:bash
V:5.3-r1
D:!bash-legacy so:libcrypto.so.3>=3
"""


def fake_apk(control_text):
    """Three gzip streams, like a real .apk: signature, control, data."""
    streams = [gzip.compress(part) for part in (b"signature", control_text.encode(), b"data")]
    return b"".join(streams), "Q1" + base64.b64encode(hashlib.sha1(streams[1]).digest()).decode()


class AlpineTests(helpers.ConfigDirCase):
    def setUp(self):
        super().setUp()
        self.packages = alpine.parse_index(INDEX, "main")

    def test_the_index_is_read_with_dependencies_and_what_each_package_provides(self):
        ssh = next(p for p in self.packages if p["name"] == "openssh-server")
        self.assertEqual((ssh["version"], ssh["file"], ssh["size"]), ("10.3-r2", "openssh-server-10.3-r2.apk", 500))
        self.assertIn("so:libcrypto.so.3", ssh["depends"])

    def test_dependencies_come_first_once_each_and_the_preferred_provider_wins(self):
        names = [p["name"] for p in alpine.resolve(["openssh-server", "bash"], self.packages)]
        self.assertEqual(names, ["openssh-server-common", "libcrypto3", "busybox-binsh", "openssh-server", "bash"])
        with self.assertRaisesRegex(alpine.AlpineError, "no package called"):
            alpine.resolve(["no-such-thing"], self.packages)
        broken = alpine.parse_index("P:x\nV:1\nD:so:libmissing.so.1\n", "main")
        with self.assertRaisesRegex(alpine.AlpineError, "libmissing"):
            alpine.resolve(["x"], broken)

    def test_a_download_is_kept_only_when_its_control_section_matches_the_index(self):
        data, checksum = fake_apk("pkgname = demo\n")
        pkg = {"name": "demo", "file": "demo-1.apk", "repo": "main", "checksum": checksum}
        with mock.patch.object(alpine, "_get", return_value=data) as get:
            path = alpine.fetch(pkg)
            self.assertTrue(path.startswith(self.config_root) and os.path.isfile(path))
            alpine.fetch(pkg)                          # cached and still matching: no second download
            self.assertEqual(get.call_count, 1)
        other, _ = fake_apk("pkgname = evil\n")
        os.remove(path)
        with mock.patch.object(alpine, "_get", return_value=other), \
                self.assertRaisesRegex(alpine.AlpineError, "does not match"):
            alpine.fetch(pkg)
        self.assertFalse(os.path.exists(path))
        with self.assertRaises(alpine.AlpineError):
            alpine.control_checksum(b"not gzip at all")
        with self.assertRaises(alpine.AlpineError):
            alpine._get("http://dl-cdn.alpinelinux.org/x")


class FakeAdb:
    def __init__(self):
        self.pushed, self.shells = [], []

    def push(self, serial, local, remote):
        self.pushed.append((os.path.basename(local), remote))

    def shell(self, serial, command, timeout=None):
        self.shells.append(command)


class StagingTests(unittest.TestCase):
    def setUp(self):
        self.root = self._tmp()
        runtime = os.path.join(self.root, "android", "store", "runtime")
        os.makedirs(runtime)
        for name in ("alpine-minirootfs-3.24.2-armv7.tar.gz", "proot-armv7"):
            open(os.path.join(runtime, name), "w").close()

    def _tmp(self):
        path = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, path, True)
        return path

    def test_a_stock_tablet_gets_proot_and_the_packages_a_rooted_one_only_the_rootfs(self):
        adb = FakeAdb()
        with mock.patch.object(alpine, "download", return_value=["/c/musl-1.apk", "/c/bash-5.apk"]):
            warnings = linuxenv.stage_over_usb(adb, "S", self.root, rooted=False, say=lambda t: None)
        self.assertEqual(warnings, [])
        self.assertEqual([p[1] for p in adb.pushed],
                         ["/sdcard/MyTabletServer/rootfs.tar.gz", "/sdcard/MyTabletServer/proot-armv7",
                          "/sdcard/MyTabletServer/linux-packages/musl-1.apk",
                          "/sdcard/MyTabletServer/linux-packages/bash-5.apk"])
        rooted = FakeAdb()
        linuxenv.stage_over_usb(rooted, "S", self.root, rooted=True, say=lambda t: None)
        self.assertEqual([p[1] for p in rooted.pushed], ["/sdcard/MyTabletServer/rootfs.tar.gz"])

    def test_without_internet_on_the_pc_the_tablet_is_left_to_download_them(self):
        adb = FakeAdb()
        with mock.patch.object(alpine, "download", side_effect=alpine.AlpineError("offline")):
            warnings = linuxenv.stage_over_usb(adb, "S", self.root, rooted=False, say=lambda t: None)
        self.assertIn("download them itself", warnings[0])
        self.assertEqual(len(adb.pushed), 2)

    def test_the_status_line_says_what_to_do(self):
        self.assertIn("tablet linux install", linuxenv._status_line({"installed": False}))
        line = linuxenv._status_line({"installed": True, "mode": "proot", "port": 8022, "running": True,
                                      "packages": True, "password": "x"})
        self.assertIn("port 8022 is up", line)
        self.assertIn("tablet linux key", line)


if __name__ == "__main__":
    unittest.main()
