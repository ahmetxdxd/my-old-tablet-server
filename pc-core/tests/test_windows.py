"""What differs on Windows, checked on any system by pretending to be there."""

import datetime
import io
import os
import subprocess
import sys
import unittest
from unittest import mock

import helpers
from mytablet import compat, installer, pctools, service


class WindowsTests(helpers.ConfigDirCase):
    def test_the_firewall_rule_lets_only_the_lan_in(self):
        with mock.patch.object(service.os, "name", "nt"):
            commands, subnet = service.firewall_commands(5056, "192.168.7.20")
            text = service.firewall_text(5056, "192.168.7.20")
        self.assertEqual(subnet, "192.168.7.0/24")
        self.assertEqual(commands[0][:3], ["netsh", "advfirewall", "firewall"])
        self.assertIn("localport=5056", text)
        self.assertIn('"name=My Tablet Server PC agent"', text)      # quoted for cmd.exe
        self.assertIn("remoteip=192.168.7.0/24", text)

    def test_the_pc_agent_tool_shows_the_firewall_command(self):
        with mock.patch.object(service, "lan_address", return_value="10.0.0.5"), \
                mock.patch.dict(os.environ, {"PC_AGENT_PORT": "6000"}):
            ok, _message, data = pctools.run_action("pcagent", "firewall")
        self.assertTrue(ok)
        self.assertIn("10.0.0.0/24", data["report"])
        self.assertIn("6000", data["report"])

    def test_console_output_that_does_not_decode_is_no_crash(self):
        kwargs = dict(compat.TEXT, encoding="utf-8")
        out = subprocess.run([sys.executable, "-c", r"import sys; sys.stdout.buffer.write(b'a\xff')"],
                             capture_output=True, **kwargs).stdout
        self.assertEqual(out, "a�")
        stream = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
        with mock.patch.object(sys, "stdout", stream):
            compat.safe_console()
            print("\u015f 🎉", flush=True)

    def test_the_time_zone_is_a_fixed_offset_there(self):
        class Clock(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 1, 1)

            def astimezone(self, tz=None):
                return self.replace(tzinfo=datetime.timezone(datetime.timedelta(hours=3)))
        with mock.patch.dict(os.environ, {"TZ": ""}), mock.patch.object(installer.os, "readlink", side_effect=OSError, create=True), \
                mock.patch("builtins.open", side_effect=OSError), mock.patch.object(installer.datetime, "datetime", Clock), \
                mock.patch.object(installer.os, "name", "nt"):
            self.assertEqual(installer.host_zone(), "Etc/GMT-3")


if __name__ == "__main__":
    unittest.main()
