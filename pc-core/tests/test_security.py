"""Ported security tests: request signing, PC agent validation, dashboard hardening."""

import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

import helpers  # noqa: F401  (sets sys.path)
from mytablet import panel_auth
from mytablet.ui import server as dash


class PanelAuthTests(unittest.TestCase):
    token = "ab" * 32

    def test_valid_signature_is_accepted(self):
        v = panel_auth.Verifier(self.token)
        h = panel_auth.sign(self.token, "POST", "/api/action", b'{"a":1}')
        self.assertEqual(v.verify("POST", "/api/action", b'{"a":1}', h), (True, "ok"))

    def test_replay_is_rejected(self):
        v = panel_auth.Verifier(self.token)
        h = panel_auth.sign(self.token, "GET", "/api/status", b"")
        self.assertTrue(v.verify("GET", "/api/status", b"", h)[0])
        self.assertEqual(v.verify("GET", "/api/status", b"", h), (False, "replay"))

    def test_tampering_is_rejected(self):
        h = panel_auth.sign(self.token, "POST", "/api/action", b'{"action":"volume_set"}')
        self.assertFalse(panel_auth.Verifier(self.token).verify("POST", "/api/action", b'{"action":"poweroff"}', h)[0])
        h = panel_auth.sign(self.token, "POST", "/api/action", b"x")
        self.assertFalse(panel_auth.Verifier(self.token).verify("GET", "/api/action", b"x", h)[0])

    def test_wrong_token_and_clock_skew(self):
        v = panel_auth.Verifier(self.token)
        h = panel_auth.sign("00" * 32, "GET", "/p", b"")
        self.assertEqual(v.verify("GET", "/p", b"", h), (False, "bad signature"))
        h = panel_auth.sign(self.token, "GET", "/p", b"", now=time.time() - 600)
        self.assertEqual(v.verify("GET", "/p", b"", h), (False, "clock skew"))

    def test_fingerprint_does_not_reveal_token(self):
        self.assertNotIn(self.token[:8], panel_auth.fingerprint(self.token))


class PcAgentTests(helpers.ConfigDirCase):
    def setUp(self):
        super().setUp()
        from mytablet import agent
        self.agent = agent

    def test_only_private_addresses_are_allowed(self):
        for ok in ("127.0.0.1", "192.168.1.50", "10.1.2.3", "172.16.5.5", "169.254.1.1", "::1", "::ffff:192.168.0.9"):
            self.assertTrue(self.agent.client_allowed(ok), ok)
        for bad in ("8.8.8.8", "203.0.113.9", "not-an-ip", ""):
            self.assertFalse(self.agent.client_allowed(bad), bad)

    def test_clean_text_and_volume_validation(self):
        self.assertEqual(self.agent.clean_text("hi\x00\n\x1b[31mthere", 50), "hi   [31mthere")
        with self.assertRaises(self.agent.ActionError):
            self.agent.act_volume_set({"level": "1; reboot"})

    def test_power_actions_disabled_by_default(self):
        for name in ("poweroff", "reboot"):
            with self.assertRaises(self.agent.ActionError):
                self.agent.ACTIONS[name]({})

    def test_token_file_is_private(self):
        from mytablet import config
        self.assertEqual(len(self.agent.load_token()), 64)
        if os.name != "nt":
            self.assertEqual(os.stat(config.token_file()).st_mode & 0o777, 0o600)
            self.assertEqual(os.stat(config.config_dir()).st_mode & 0o777, 0o700)

    def test_rate_limiter(self):
        limiter = self.agent.RateLimiter(limit=3, window=60)
        for _ in range(3):
            limiter.fail("10.0.0.9")
        self.assertTrue(limiter.blocked("10.0.0.9"))
        self.assertFalse(limiter.blocked("10.0.0.10"))


class DashboardServerTests(unittest.TestCase):
    PORT = 5199

    @classmethod
    def setUpClass(cls):
        cls._cfg = tempfile.mkdtemp()
        os.environ["TABLET_CONFIG_DIR"] = cls._cfg
        cls.httpd = dash.create_server(cls.PORT)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.PORT}"
        html = urllib.request.urlopen(cls.base + "/").read().decode()
        cls.token = html.split('name="tablet-token" content="')[1].split('"')[0]

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        os.environ.pop("TABLET_CONFIG_DIR", None)

    def call(self, method, path, body=None, headers=None, token=True):
        h = {"Content-Type": "application/json"} if method == "POST" else {}
        if token:
            h["X-Tablet-Token"] = self.token
        h.update(headers or {})
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers, exc.read()

    def test_token_injected(self):
        self.assertGreater(len(self.token), 20)
        self.assertNotIn("__TABLET_TOKEN__", urllib.request.urlopen(self.base + "/").read().decode())

    def test_api_requires_token(self):
        self.assertEqual(self.call("GET", "/api/battery", token=False)[0], 401)
        self.assertEqual(self.call("POST", "/api/action", {"action": "reboot"}, token=False)[0], 401)

    def test_foreign_host_origin_and_content_type(self):
        self.assertEqual(self.call("GET", "/api/battery", headers={"Host": "evil.example:5199"})[0], 403)
        self.assertEqual(self.call("POST", "/api/action", {"action": "reboot"}, headers={"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.call("POST", "/api/action", {"action": "reboot"}, headers={"Content-Type": "text/plain"})[0], 415)

    def test_no_cors_and_no_static_files(self):
        for path in ("/", "/api/battery"):
            self.assertIsNone(self.call("GET", path)[1].get("Access-Control-Allow-Origin"))
        self.assertEqual(self.call("OPTIONS", "/api/action")[0], 405)
        self.assertEqual(self.call("GET", "/server.py")[0], 404)
        self.assertEqual(self.call("GET", "/index.html.bak")[0], 404)

    def test_injection_and_missing_input_are_refused(self):
        for payload in (
            {"action": "retro_game", "game": "x; touch /tmp/pwned"},
            {"action": "radio", "genre": "$(id)"},
            {"action": "screensaver", "kind": "../../etc/passwd"},
            {"action": "second_screen_start", "position": "right; id"},
            {"action": "volume", "level": "80; reboot"},
            {"action": "play_sound"},                      # the old dead buttons: they need an input
            {"action": "play_sound", "path": "../../etc/passwd"},
            {"action": "watch"},
            {"action": "store_install", "id": "a;b"},
            {"action": "not_an_action"},
            {"action": "volume", "level": 5, "device_id": "a b;c"},
        ):
            self.assertEqual(self.call("POST", "/api/action", payload)[0], 400, payload)
        self.assertEqual(self.call("POST", "/api/connect_wifi", {"ip": "1.2.3.4; id"})[0], 400)
        self.assertEqual(self.call("POST", "/api/set_active", {"device_id": "a b;c"})[0], 400)

    def test_allow_list_is_callables_and_covers_tablet_actions(self):
        table = self.httpd.app.actions
        from mytablet import actions
        self.assertTrue(set(actions.TABLET_ACTIONS).issubset(table))
        for name, (function, is_long) in table.items():
            self.assertTrue(callable(function), name)
            self.assertIsInstance(is_long, bool)


if __name__ == "__main__":
    unittest.main()
