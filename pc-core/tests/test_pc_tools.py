"""v4 PC pieces: shortcuts, rules and webhooks, PC tools, code pairing and the new agent endpoints."""

import json
import os
import threading
import time
import shutil
import tempfile
import unittest
import urllib.error
import urllib.request

import helpers
from mytablet import agent, config, panel_auth, pcshortcuts, pctools, rules

ANDROID_SERVER = os.path.join(helpers.PC_DIR, "..", "android", "server")


class ShortcutTests(helpers.ConfigDirCase):
    def test_add_list_update_remove_and_ids(self):
        a = pcshortcuts.add({"name": "Terminal", "kind": "command", "target": "konsole", "icon": "💲", "group": "Apps"})
        b = pcshortcuts.add({"name": "Docs", "kind": "url", "target": "https://example.org/docs"})
        self.assertEqual((a["id"], b["id"]), ("s1", "s2"))
        public = pcshortcuts.public_list()
        self.assertEqual([s["name"] for s in public], ["Terminal", "Docs"])
        self.assertNotIn("target", public[0], "the tablet never sees command lines")
        pcshortcuts.update("s1", {"name": "Shell", "kind": "command", "target": "bash"})
        pcshortcuts.move("s2", -1)
        self.assertEqual([s["id"] for s in pcshortcuts.load()], ["s2", "s1"])
        pcshortcuts.remove("s2")
        self.assertEqual([s["name"] for s in pcshortcuts.load()], ["Shell"])
        self.assertEqual(pcshortcuts.add({"name": "x", "kind": "keys", "target": "ctrl+alt+t"})["id"], "s2")

    def test_bad_entries_are_refused(self):
        for bad in ({"name": "", "target": "ls"}, {"name": "x", "kind": "shell", "target": "ls"},
                    {"name": "x", "kind": "url", "target": "javascript:alert(1)"},
                    {"name": "x", "kind": "url", "target": "file:///etc/passwd"},
                    {"name": "x", "kind": "keys", "target": "ctrl+`rm`"},
                    {"name": "x", "kind": "command", "target": ""},
                    {"name": "x", "kind": "command", "target": "'unclosed"}):
            with self.assertRaises(pcshortcuts.ShortcutError, msg=bad):
                pcshortcuts.add(bad)

    def test_run_unknown_or_missing_program(self):
        self.assertFalse(pcshortcuts.run("s9")[0])
        pcshortcuts.add({"name": "Nope", "kind": "command", "target": "no-such-program-xyz --flag"})
        ok, message = pcshortcuts.run("s1")
        self.assertFalse(ok)
        self.assertIn("not found", message)


class MacroTests(helpers.ConfigDirCase):
    def test_macro_validation_and_run(self):
        item = pcshortcuts.add({"name": "Build", "kind": "macro", "color": "#FF8800", "confirm": True,
                                "target": "keys ctrl+s\n\n  wait 200\n# comment\ncommand make"})
        self.assertEqual((item["color"], item["confirm"]), ("#ff8800", True))
        self.assertEqual(pcshortcuts.public_list()[0]["confirm"], True)
        self.assertNotIn("target", pcshortcuts.public_list()[0])
        for bad in ("", "jump 3", "wait 0", "wait 99999", "url ftp://x", "keys ctrl;rm", "\n".join(["keys a"] * 21),
                    "wait 9000\nwait 9000"):
            with self.assertRaises(pcshortcuts.ShortcutError, msg=bad):
                pcshortcuts.add({"name": "x", "kind": "macro", "target": bad})
        with self.assertRaises(pcshortcuts.ShortcutError):
            pcshortcuts.add({"name": "x", "kind": "url", "target": "https://a.org", "color": "red"})
        done, waits = [], []
        original = pcshortcuts._run_one
        pcshortcuts._run_one = lambda name, kind, target: done.append((kind, target)) or (True, "ok")
        self.addCleanup(setattr, pcshortcuts, "_run_one", original)
        ok, message = pcshortcuts.run(item["id"], sleep=waits.append, background=False)
        self.assertTrue(ok, message)
        self.assertEqual(done, [("keys", "ctrl+s"), ("command", "make")])
        self.assertEqual(waits, [0.2])


class RuleTests(helpers.ConfigDirCase):
    def status(self, cpu=10, temp=50, battery=None):
        return {"cpu": {"percent": cpu}, "memory": {"total": 100, "used": 40}, "temps": [{"label": "cpu", "c": temp}],
                "battery": battery, "gpu": None}

    def test_validation(self):
        with self.assertRaises(rules.RuleError):
            rules.add_rule({"name": "x", "when": {"kind": "boom", "value": 1}, "then": {"kind": "notify", "title": "t"}})
        with self.assertRaises(rules.RuleError):
            rules.add_rule({"name": "x", "when": {"kind": "time", "value": "25:00"}, "then": {"kind": "notify", "title": "t"}})
        with self.assertRaises(rules.RuleError):
            rules.add_rule({"name": "x", "when": {"kind": "cpu_above", "value": 90}, "then": {"kind": "value", "key": "bad key!"}})
        with self.assertRaises(rules.RuleError):
            rules.add_rule({"name": "x", "when": {"kind": "process_started", "value": "a;b"}, "then": {"kind": "notify", "title": "t"}})
        rule = rules.add_rule({"name": "Hot", "when": {"kind": "temp_above", "value": "80", "for": 0},
                               "then": {"kind": "notify", "title": "Hot {value}", "level": "warn"}})
        self.assertEqual(rule["id"], "r1")
        self.assertEqual(rule["when"]["value"], 80.0)

    def test_activity_conditions(self):
        class Sense:
            front, mic, cam = None, None, False

            def foreground_app(self):
                return self.front

            def mic_in_use(self):
                return self.mic

            def camera_in_use(self):
                return self.cam
        sense = Sense()
        for kind, value in (("music_playing", "ignored"), ("app_in_front", "Blender.exe"), ("mic_in_use", None), ("camera_in_use", None)):
            rules.add_rule({"name": kind, "when": {"kind": kind, "value": value}, "then": {"kind": "notify", "title": kind + " {value}"}})
        self.assertIsNone(rules.load()["rules"][0]["when"]["value"])
        with self.assertRaises(rules.RuleError):
            rules.add_rule({"name": "x", "when": {"kind": "app_in_front", "value": ""}, "then": {"kind": "notify", "title": "t"}})
        sent = []
        status = {"media": None}
        engine = rules.Engine(lambda: status, sender=lambda body: (sent.append(body["title"]) or (True, "ok")), sense=sense)
        engine.check()
        self.assertEqual(sent, [])              # nothing known: nothing fires
        status["media"] = {"status": "Playing", "artist": "A", "title": "Song"}
        sense.front, sense.mic, sense.cam = "blender", True, True
        engine.check()
        self.assertEqual(sorted(sent), ["app_in_front Blender.exe", "camera_in_use camera", "mic_in_use microphone", "music_playing A - Song"])

    @unittest.skipIf(os.name == "nt", "reads Linux /proc; Windows asks the registry")
    def test_sense_on_fake_proc(self):
        from mytablet import pcsense
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        sub = os.path.join(tmp, "asound", "card0", "pcm0c", "sub0")
        os.makedirs(sub)
        with open(os.path.join(sub, "status"), "w") as fh:
            fh.write("closed\n")
        self.assertFalse(pcsense.mic_in_use(os.path.join(tmp, "asound")))
        with open(os.path.join(sub, "status"), "w") as fh:
            fh.write("state: RUNNING\nowner_pid   : 42\n")
        self.assertTrue(pcsense.mic_in_use(os.path.join(tmp, "asound")))
        self.assertIsNone(pcsense.mic_in_use(os.path.join(tmp, "missing")))
        fd = os.path.join(tmp, "proc", "42", "fd")
        os.makedirs(fd)
        dev = os.path.join(tmp, "video0")
        open(dev, "w").close()
        os.symlink("/dev/null", os.path.join(fd, "0"))
        self.assertFalse(pcsense.camera_in_use(os.path.join(tmp, "proc"), dev))
        os.symlink("/dev/video0", os.path.join(fd, "5"))
        self.assertTrue(pcsense.camera_in_use(os.path.join(tmp, "proc"), dev))
        self.assertFalse(pcsense.camera_in_use(os.path.join(tmp, "proc"), os.path.join(tmp, "none*")))

    def test_fires_once_then_rearms(self):
        rules.add_rule({"name": "Busy", "when": {"kind": "cpu_above", "value": 80, "for": 0},
                        "then": {"kind": "notify", "title": "CPU {value}%"}})
        sent = []
        clock = [1000.0]
        current = {"s": self.status(cpu=95)}
        engine = rules.Engine(lambda: current["s"], sender=lambda body: (sent.append(body) or (True, "ok")), clock=lambda: clock[0])
        engine.check()
        engine.check()
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["title"], "CPU 95%")
        current["s"] = self.status(cpu=10)
        engine.check()
        current["s"] = self.status(cpu=99)
        engine.check()
        self.assertEqual(len(sent), 2)

    def test_hold_time_and_battery_and_time_rules(self):
        rules.add_rule({"name": "Low", "when": {"kind": "battery_below", "value": 20, "for": 60},
                        "then": {"kind": "value", "key": "pc.battery", "value": "{value}%"}})
        rules.add_rule({"name": "Morning", "when": {"kind": "time", "value": "07:30"},
                        "then": {"kind": "show_page", "page": "Morning", "seconds": 120}})
        sent = []
        clock = [0.0]
        engine = rules.Engine(lambda: self.status(battery={"percent": 12}), sender=lambda b: (sent.append(b) or (True, "")),
                              clock=lambda: clock[0])
        morning = time.strptime("2026-11-28 07:30", "%Y-%m-%d %H:%M")
        engine.check(now_struct=morning)
        self.assertEqual([b["kind"] for b in sent], ["show_page"])
        clock[0] = 61
        engine.check(now_struct=morning)
        self.assertEqual([b["kind"] for b in sent], ["show_page", "value"])
        self.assertEqual(sent[1]["value"], "12%")

    def test_paused_rules_do_nothing(self):
        rules.add_rule({"name": "Busy", "when": {"kind": "cpu_above", "value": 1}, "then": {"kind": "notify", "title": "t"}})
        rules.set_enabled(False)
        engine = rules.Engine(lambda: self.status(cpu=99), sender=lambda b: self.fail("must not send"))
        self.assertEqual(engine.check(), [])

    def test_webhook_secret(self):
        hook = rules.add_hook({"name": "CI", "then": {"kind": "notify", "title": "Build"}})
        self.assertEqual(rules.run_hook(hook["id"], "x" * 24, {})[0], 404)
        self.assertEqual(rules.run_hook("h9", hook["secret"], {})[0], 404)
        sent = []
        original = rules.send_to_tablet
        rules.send_to_tablet = lambda body: (sent.append(body) or (True, "shown"))
        try:
            status, reply = rules.run_hook(hook["id"], hook["secret"], {"message": "green", "level": "ok"})
        finally:
            rules.send_to_tablet = original
        self.assertEqual(status, 200)
        self.assertEqual(sent[0], {"kind": "notify", "title": "Build", "message": "green", "level": "ok", "source": "pc"})

    def test_push_bodies_match_the_tablet(self):
        with open(os.path.join(ANDROID_SERVER, "notify.py"), encoding="utf-8") as fh:
            src = fh.read()
        for kind in rules.ACTIONS:
            self.assertIn(f'kind == "{kind}"', src, f"the tablet's panel_push does not know {kind}")


class PcToolTests(helpers.ConfigDirCase):
    def test_schema_has_the_pc_tools(self):
        self.assertEqual(set(pctools.pc_tools()), set(pctools.STATUS))

    def test_every_action_has_a_handler(self):
        for tool_id, tool in pctools.pc_tools().items():
            for action in tool["actions"]:
                self.assertTrue(action["id"], tool_id)
        with self.assertRaises(pctools.ToolError):
            pctools.run_action("speakers", "explode")
        with self.assertRaises(pctools.ToolError):
            pctools.spec("nope")

    def test_values_round_trip_and_validation(self):
        reply = pctools.set_values("pcagent", {"allow_kill": True, "ping_host": "router.lan", "unknown": 1})
        self.assertTrue(reply["success"])
        self.assertTrue(config.agent_settings()["allow_kill"], "pcagent settings live in agent.json")
        self.assertEqual(pctools.values("pcagent")["ping_host"], "router.lan")
        with self.assertRaises(pctools.ToolError):
            pctools.set_values("pcagent", {"ping_host": "bad host;rm"})
        with self.assertRaises(pctools.ToolError):
            pctools.set_values("pcagent", {"allow_kill": "yes"})
        pctools.set_values("rules", {"enabled": False})
        self.assertFalse(rules.load()["enabled"])

    def test_every_status_has_the_shape(self):
        for tool_id, st in pctools.all_status().items():
            self.assertIn(st["state"], ("ok", "off", "warn", "error"), tool_id)
            self.assertIsInstance(st["summary"], str)
            self.assertIsInstance(st["metrics"], list)

    def test_rotate_makes_a_new_token(self):
        before = config.token()
        ok, _message, _data = pctools.run_action("pcagent", "rotate")
        self.assertTrue(ok)
        self.assertNotEqual(before, config.token())


class PairingTests(helpers.ConfigDirCase):
    def test_claim_with_the_right_code(self):
        token = agent.load_token()
        code, _ = agent.start_pairing()
        nonce = panel_auth.new_nonce()
        status, reply = agent.claim({"nonce": nonce, "proof": panel_auth.claim_proof(code, nonce)})
        self.assertEqual(status, 200)
        self.assertEqual(panel_auth.claim_open(code, nonce, reply), token)
        self.assertIsNone(agent.pairing_code(), "a code works once")

    def test_wrong_codes_end_pairing(self):
        code, _ = agent.start_pairing()
        wrong = "%06d" % ((int(code) + 1) % 1000000)
        for _ in range(agent.PAIR_MAX_FAILS):
            nonce = panel_auth.new_nonce()
            status, _ = agent.claim({"nonce": nonce, "proof": panel_auth.claim_proof(wrong, nonce)})
            self.assertEqual(status, 403)
        self.assertIsNone(agent.pairing_code())

    def test_expired_and_missing_code(self):
        agent.start_pairing(seconds=-1)
        nonce = panel_auth.new_nonce()
        self.assertEqual(agent.claim({"nonce": nonce, "proof": "x"})[0], 403)
        self.assertEqual(agent.claim({"nonce": "short", "proof": "x"})[0], 403)


class AgentHttpTests(helpers.ConfigDirCase):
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

    def call(self, method, path, payload=None, signed=True):
        body = json.dumps(payload).encode() if payload is not None else b""
        headers = panel_auth.sign(self.token, method, path, body) if signed else {}
        if body:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=body or None, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read().decode() or "{}")

    def test_new_endpoints_need_a_signature(self):
        for path in ("/api/shortcuts", "/api/tools", "/api/tool/speakers"):
            self.assertEqual(self.call("GET", path, signed=False)[0], 401, path)
        self.assertEqual(self.call("POST", "/api/tool/updates", {"action": "check"}, signed=False)[0], 401)

    def test_shortcuts_tools_and_tool_settings(self):
        pcshortcuts.add({"name": "Terminal", "kind": "command", "target": "konsole"})
        status, data = self.call("GET", "/api/shortcuts")
        self.assertEqual((status, [s["id"] for s in data["shortcuts"]]), (200, ["s1"]))
        status, data = self.call("GET", "/api/tools")
        self.assertEqual(set(data["status"]), set(pctools.pc_tools()))
        status, data = self.call("GET", "/api/tool/shortcuts")
        self.assertEqual((status, data["tool"]["id"]), (200, "shortcuts"))
        self.assertEqual(self.call("GET", "/api/tool/nope")[0], 404)
        status, data = self.call("POST", "/api/tool/pcagent", {"values": {"share_media": False}})
        self.assertTrue(data["success"])
        self.assertFalse(config.agent_settings()["share_media"])
        status, data = self.call("POST", "/api/tool/speakers", {"action": "explode"})
        self.assertEqual(status, 400)

    def test_kill_needs_permission_and_shortcut_needs_an_id(self):
        status, data = self.call("POST", "/api/action", {"action": "kill", "pid": 999999})
        self.assertEqual(status, 400)
        self.assertIn("off", data["message"])
        status, data = self.call("POST", "/api/action", {"action": "shortcut", "id": "../../bin/sh"})
        self.assertEqual(status, 400)

    def test_status_has_the_v4_fields(self):
        status, data = self.call("GET", "/api/status")
        self.assertEqual(status, 200)
        for key in ("gpu", "ping", "processes", "kill_allowed"):
            self.assertIn(key, data)

    def test_pair_claim_over_http(self):
        code, _ = agent.start_pairing()
        nonce = panel_auth.new_nonce()
        status, reply = self.call("POST", "/api/pair/claim", {"nonce": nonce, "proof": panel_auth.claim_proof(code, nonce)}, signed=False)
        self.assertEqual(status, 200)
        self.assertEqual(panel_auth.claim_open(code, nonce, reply), self.token)

    def test_unknown_hook_counts_as_a_failure(self):
        for _ in range(agent.LIMITER.limit):
            self.assertEqual(self.call("POST", "/hook/h1/" + "a" * 20, {}, signed=False)[0], 404)
        self.assertEqual(self.call("POST", "/hook/h1/" + "a" * 20, {}, signed=False)[0], 429)


if __name__ == "__main__":
    unittest.main()
