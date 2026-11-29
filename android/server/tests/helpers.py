"""Shared test setup. Import this module first: it points the server at throw-away folders and gives
tests a fake Android bridge and a fake `su`, so nothing here ever touches a real device or this PC."""

import base64
import os
import re
import shutil
import sys
import tempfile

APP = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
ROOT = os.path.abspath(os.path.join(APP, "..", ".."))
SCRATCH = tempfile.mkdtemp(prefix="tablet-server-test-")
os.environ["HERMES_HOME"] = os.path.join(SCRATCH, "hermes")
os.makedirs(os.environ["HERMES_HOME"])
os.environ["TABLET_PANEL_CONFIG"] = os.path.join(SCRATCH, "etc", "config.json")
os.environ["TABLET_FILES_DIR"] = os.path.join(SCRATCH, "files")
os.environ["TABLET_DROP_DIR"] = os.path.join(SCRATCH, "drop")
os.environ["TABLET_BRIDGE_TOKEN"] = "test-token"
sys.path.insert(0, APP)

import bridge  # noqa: E402
import root  # noqa: E402


class FakeBridge:
    """Records every bridge call; replies "OK" unless a reply was set for that command."""

    def __init__(self):
        self.calls = []
        self.replies = {}

    def __call__(self, command, argument, timeout):
        self.calls.append((command, argument))
        reply = self.replies.get(command, "OK")
        return reply(argument) if callable(reply) else reply

    def commands(self):
        return [c for c, _ in self.calls]

    def args(self, command):
        return [a for c, a in self.calls if c == command]


class FakeRoot:
    """Stands in for `su`. rules: (substring of the command, output, exit code)."""

    def __init__(self, enabled=True):
        self.enabled = enabled
        self.commands = []
        self.rules = [("test -f /data/local/linux/bin/busybox", "", 1)]   # Linux is not installed unless a test says so

    def rule(self, needle, output="", code=0):
        self.rules.insert(0, (needle, output, code))

    def __call__(self, command, timeout, mount_master=False):
        self.commands.append(command)
        if not self.enabled:
            return 1, "su: not allowed"
        for needle, output, code in self.rules:
            if needle in command:
                return code, output
        return 0, "uid=0(root)" if command.strip() == "id" else ""

    def scripts(self):
        """Every command with the environment prelude cut off."""
        return [c.split("\n", 1)[1] if c.startswith("export PATH=") else c for c in self.commands]

    def decoded_chroot_commands(self):
        out = []
        for command in self.commands:
            for blob in re.findall(r"echo ([A-Za-z0-9+/=]{16,}) \|", command):
                out.append(base64.b64decode(blob).decode())
        return out


def install_fakes(case, with_root=False):
    """Swaps in a fake bridge and a fake su for one test case. Returns (bridge, root)."""
    fake_bridge, fake_root = FakeBridge(), FakeRoot(enabled=with_root)
    original = (bridge.TRANSPORT, root._exec, dict(root._state))
    bridge.TRANSPORT = fake_bridge
    root._exec = fake_root
    root._state.update(available=None, env={})   # env {}: never goes looking for zygote
    root.available(refresh=True)
    import linux
    linux.forget_cache()

    def restore():
        bridge.TRANSPORT, root._exec = original[0], original[1]
        root._state.clear()
        root._state.update(original[2])

    case.addCleanup(restore)
    return fake_bridge, fake_root


def scratch_dir(case):
    path = tempfile.mkdtemp(dir=SCRATCH)
    case.addCleanup(shutil.rmtree, path, ignore_errors=True)
    return path
