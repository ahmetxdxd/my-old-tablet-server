"""v4 PC app pieces: the QR encoder, the new commands and the dashboard's v4 API and script."""

import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stderr, redirect_stdout

import helpers
from mytablet import pcshortcuts, qr, rules, toolcli
from mytablet.ui import server as dash

UI_DIR = os.path.join(helpers.PC_DIR, "mytablet", "ui")


class QrTests(unittest.TestCase):
    LENGTHS = (1, 14, 26, 42, 62, 84, 106, 122, 152, 180, 213)

    def test_sizes_and_finder_patterns(self):
        for n in self.LENGTHS:
            grid = qr.encode("a" * n)
            size = len(grid)
            self.assertEqual((size - 17) % 4, 0)
            self.assertTrue(all(len(row) == size for row in grid))
            for x0, y0 in ((0, 0), (size - 7, 0), (0, size - 7)):
                ring = [grid[y0][x0 + i] for i in range(7)] + [grid[y0 + 6][x0 + i] for i in range(7)]
                self.assertTrue(all(ring), f"finder pattern at {x0},{y0} for {n} bytes")
                self.assertTrue(grid[y0 + 3][x0 + 3])

    def test_too_long(self):
        with self.assertRaises(ValueError):
            qr.encode("x" * 214)

    def test_outputs(self):
        self.assertTrue(qr.svg("hello").startswith("<svg"))
        self.assertTrue(qr.pbm("hello").startswith("P1\n"))
        self.assertIn("█", qr.terminal("hello"))

    @unittest.skipUnless(shutil.which("zbarimg"), "zbarimg not installed")
    def test_a_real_reader_decodes_every_version(self):
        tmp = tempfile.mkdtemp()
        try:
            for n in self.LENGTHS:
                text = ("mts-pair:http://192.168.1.50:5056#123456" + "ab" * 120)[:n]
                path = os.path.join(tmp, "q.pbm")
                with open(path, "w") as fh:
                    fh.write(qr.pbm(text))
                out = subprocess.run(["zbarimg", "-q", "--raw", path], stdout=subprocess.PIPE, text=True, timeout=20).stdout
                self.assertEqual(out.rstrip("\n"), text, f"{n} bytes")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class CliTests(helpers.ConfigDirCase):
    def run_cli(self, fn, args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = fn(args)
        return code, out.getvalue(), err.getvalue()

    def test_parse(self):
        self.assertTrue(toolcli.parse_value({"key": "a", "type": "bool"}, "on"))
        self.assertFalse(toolcli.parse_value({"key": "a", "type": "bool"}, "off"))
        self.assertEqual(toolcli.parse_value({"key": "a", "type": "int"}, "42"), 42)
        with self.assertRaises(toolcli.CliError):
            toolcli.parse_value({"key": "a", "type": "bool"}, "maybe")
        self.assertEqual(toolcli.parse_pairs(["a=1", "b=x=y"]), {"a": "1", "b": "x=y"})
        with self.assertRaises(toolcli.CliError):
            toolcli.parse_pairs(["novalue"])

    def test_layout_pages_shows_titles(self):
        layout = {"pages": [{"title": "Home", "widgets": [{"type": "clock"}]},
                            {"title": "Spare", "hidden": True, "widgets": []}, {"widgets": []}]}
        reply = {"success": True, "data": {"layout": layout}}
        original = toolcli._remote
        toolcli._remote = lambda name, **args: reply
        self.addCleanup(setattr, toolcli, "_remote", original)
        code, out, _ = self.run_cli(toolcli.main_layout, [])
        self.assertEqual(code, 0)
        self.assertIn("1. Home", out)
        self.assertIn("2. Spare (hidden)", out)
        self.assertIn("3. Page", out)

    def test_pc_tool_show_set_and_bad_input(self):
        code, out, _ = self.run_cli(toolcli.main_tool, ["pcagent"])
        self.assertEqual(code, 0)
        self.assertIn("allow_kill", out)
        code, out, _ = self.run_cli(toolcli.main_tool, ["pcagent", "set", "allow_kill=on", "ping_host=router.lan"])
        self.assertEqual(code, 0, out)
        from mytablet import config
        self.assertTrue(config.agent_settings()["allow_kill"])
        self.assertEqual(self.run_cli(toolcli.main_tool, ["pcagent", "set", "nope=1"])[0], 2)
        self.assertEqual(self.run_cli(toolcli.main_tool, ["pcagent", "set", "allow_kill=maybe"])[0], 2)
        self.assertEqual(self.run_cli(toolcli.main_tool, ["speakers", "explode"])[0], 2)
        code, out, _ = self.run_cli(toolcli.main_tool, ["pcagent", "json"])
        self.assertEqual(json.loads(out)["tool"]["id"], "pcagent")

    def test_rules_and_shortcuts_commands(self):
        code, out, _ = self.run_cli(toolcli.main_rules, ["add-notify", "Hot", "temp_above", "85", "CPU is hot"])
        self.assertEqual(code, 0, out)
        self.assertEqual(rules.load()["rules"][0]["when"]["value"], 85.0)
        self.assertEqual(self.run_cli(toolcli.main_rules, ["add-notify", "Bad", "boom", "1", "x"])[0], 2)
        self.assertEqual(self.run_cli(toolcli.main_rules, ["off"])[0], 0)
        self.assertFalse(rules.load()["enabled"])
        self.assertIn("Hot", self.run_cli(toolcli.main_rules, ["list"])[1])
        self.assertEqual(self.run_cli(toolcli.main_shortcuts, ["add", "Term", "command", "konsole"])[0], 0)
        self.assertEqual(pcshortcuts.load()[0]["target"], "konsole")
        self.assertEqual(self.run_cli(toolcli.main_shortcuts, ["add", "Bad", "url", "ftp://x"])[0], 2)

    def test_usage_errors(self):
        for fn in (toolcli.main_push, toolcli.main_layout, toolcli.main_rules):
            self.assertEqual(self.run_cli(fn, ["nonsense"])[0], 2, fn.__name__)

    def test_commands_are_in_the_table(self):
        from mytablet import cli
        for name in ("tool", "layout", "pair", "push", "shortcuts", "rules"):
            self.assertIn(name, cli.LOOKUP)


class WizardTests(helpers.ConfigDirCase):
    def make(self, answers=(), typed=""):
        from mytablet import wizard
        lines, asked = [], []

        def ask(question, default):
            asked.append(question)
            return answers[len(asked) - 1] if len(asked) <= len(answers) else default
        w = wizard.Wizard(ask=ask, read=lambda prompt: typed, out=lines.append, sleep=lambda s: None)
        w.interactive = lambda: False
        return w, lines, asked

    def patch(self, target, name, value):
        old = getattr(target, name)
        setattr(target, name, value)
        self.addCleanup(setattr, target, name, old)

    def test_fresh_usb_tablet_is_installed_and_gets_a_template(self):
        from mytablet import adb, cli, devices, link, service
        tablet = {"id": "SER1", "type": "usb", "state": "device", "model": "Tab", "android": "4.4", "ours": False,
                  "active": True, "app_version": ""}
        installs, remote = [], []
        self.patch(adb.Adb, "available", lambda self: True)
        self.patch(devices, "scan", lambda *a, **k: [tablet])
        self.patch(cli, "run_install", lambda rest, update: installs.append(update) or 0)
        self.patch(service, "agent_responding", lambda *a: {"id": "x"})
        self.patch(link, "remote_action", lambda name, **args: remote.append((name, args)) or {"success": True, "message": "ok"})
        w, lines, asked = self.make(typed="2")
        self.assertEqual(w.run(), 0)
        self.assertEqual(installs, [False])
        self.assertIn(("layout_template", {"template": "pc"}), remote)
        self.assertNotIn("Still to do: pair the tablet (tablet pair).", lines)

    def test_nothing_found_and_no_service(self):
        from mytablet import adb, devices, service
        self.patch(adb.Adb, "available", lambda self: False)
        self.patch(devices, "scan", lambda *a, **k: [])
        self.patch(service, "agent_responding", lambda *a: None)
        w, lines, asked = self.make(answers=(False,))
        self.assertEqual(w.run(), 0)
        text = "\n".join(lines)
        self.assertIn("adb is not installed", text)
        self.assertIn("Skipped: no tablet over USB.", text)
        self.assertIn("tablet pair", text)
        self.assertEqual(len(asked), 1)          # only the service question

    def test_up_to_date_tablet_is_left_alone(self):
        from mytablet import wizard
        w, lines, asked = self.make()
        self.assertTrue(w.install({"id": "S", "type": "usb", "ours": True, "app_version": wizard._version()}))
        self.assertEqual(asked, [])


class DashboardV4Tests(unittest.TestCase):
    PORT = 5198

    @classmethod
    def setUpClass(cls):
        cls._saved = os.environ.get("TABLET_CONFIG_DIR")
        cls._cfg = tempfile.mkdtemp()
        os.environ["TABLET_CONFIG_DIR"] = cls._cfg
        cls.httpd = dash.create_server(cls.PORT)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.PORT}"
        cls.html = urllib.request.urlopen(cls.base + "/").read().decode()
        cls.token = cls.html.split('name="tablet-token" content="')[1].split('"')[0]

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        shutil.rmtree(cls._cfg, ignore_errors=True)
        if cls._saved is None:
            os.environ.pop("TABLET_CONFIG_DIR", None)
        else:
            os.environ["TABLET_CONFIG_DIR"] = cls._saved

    def call(self, path, body=None):
        headers = {"X-Tablet-Token": self.token}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method="POST" if body is not None else "GET", headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return resp.status, json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read().decode() or "{}")

    def act(self, name, **body):
        return self.call("/api/action", dict(body, action=name))

    def test_script_is_inlined_and_every_action_it_calls_exists(self):
        self.assertNotIn('src="/app.js"', self.html)
        self.assertIn("window.ON_TAB", self.html)
        with open(os.path.join(UI_DIR, "app.js"), encoding="utf-8") as fh:
            script = fh.read()
        names = set(re.findall(r'\bact\("([a-z_]+)"', script))
        self.assertTrue(names)
        self.assertEqual(names - set(self.httpd.app.actions), set())
        for path in set(re.findall(r'api\("(/api/[a-z_]+)', script)) - {"/api/action"}:
            self.assertEqual(self.call(path)[0], 200, path)

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_scripts_parse(self):
        result = subprocess.run(["node", "--check", os.path.join(UI_DIR, "app.js")], stderr=subprocess.PIPE, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_every_element_the_script_uses_exists(self):
        with open(os.path.join(UI_DIR, "app.js"), encoding="utf-8") as fh:
            ids = set(re.findall(r'\bg\("([a-z0-9-]+)"\)', fh.read()))
        missing = [i for i in ids if f'id="{i}"' not in self.html]
        self.assertEqual(missing, [])

    def test_catalog(self):
        status, data = self.call("/api/panel_catalog")
        self.assertEqual(status, 200)
        self.assertTrue(data["widgets"]["widgets"])
        self.assertTrue(data["templates"]["default"])
        self.assertTrue(data["tools"]["tools"])

    def test_shortcuts_round_trip(self):
        status, data = self.act("shortcut_save", entry={"name": "Term", "kind": "command", "target": "konsole"})
        self.assertTrue(data["success"], data)
        sid = data["data"]["id"]
        self.assertFalse(self.act("shortcut_save", entry={"name": "x", "kind": "url", "target": "javascript:1"})[1]["success"])
        self.assertEqual(self.call("/api/shortcuts")[1]["shortcuts"][0]["target"], "konsole")
        self.assertTrue(self.act("shortcut_remove", id=sid)[1]["success"])
        self.assertEqual(self.call("/api/shortcuts")[1]["shortcuts"], [])

    def test_rules_and_hooks(self):
        rule = {"name": "Busy", "when": {"kind": "cpu_above", "value": 90}, "then": {"kind": "notify", "title": "Busy"}}
        self.assertTrue(self.act("rule_save", rule=rule)[1]["success"])
        hook = self.act("hook_save", hook={"name": "CI", "then": {"kind": "notify", "title": "CI"}})[1]
        self.assertRegex(hook["data"]["url"], r"^http://[^/]+:5056/hook/h1/[A-Za-z0-9_-]{16,}$")
        data = self.call("/api/rules")[1]
        self.assertEqual(([r["name"] for r in data["rules"]], [h["name"] for h in data["hooks"]]), (["Busy"], ["CI"]))
        self.assertFalse(self.act("rule_save", rule={"name": "x", "when": {"kind": "nope"}})[1]["success"])
        self.assertTrue(self.act("rules_enabled", on=False)[1]["success"])
        self.assertFalse(self.call("/api/rules")[1]["enabled"])

    def test_pc_tools_without_a_tablet(self):
        status, data = self.act("tool_get", tool="pcagent")
        self.assertEqual(data["data"]["tool"]["id"], "pcagent")
        self.assertTrue(self.act("tool_set", tool="pcagent", values={"share_media": False})[1]["success"])
        self.assertFalse(self.act("tool_set", tool="pcagent", values={"ping_host": "a b"})[1]["success"])
        self.assertEqual(self.act("tool_get", tool="../etc")[0], 400)


if __name__ == "__main__":
    unittest.main()
