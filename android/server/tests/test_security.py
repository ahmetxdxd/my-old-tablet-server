"""Request signing, the loopback guard of the panel, and the PC-facing remote API."""

import os
import json
import threading
import time
import unittest
import urllib.error
import urllib.request

import helpers
from helpers import install_fakes

import actions
import common
import config
import panel_auth
import pclink
import remote
import root
import server

TOKEN = "ab" * 32
CONTRACT_ACTIONS = {
    "screen_off", "brightness", "volume", "screensaver", "screensaver_stop", "screensaver_option", "radio",
    "alarm_play", "alarm_stop", "alarm_list", "mode", "app", "open_panel", "reboot", "screen_on", "play_sound",
    "sound_stop", "yt", "yt_stop", "watch", "watch_stop", "anime", "cctv", "debloat", "status_text", "store_list",
    "store_install", "store_job", "set_clock", "pair", "speakers", "linux", "charging", "wifi_sync", "adb_tcp",
    "run", "logs",
}
ROOT_ONLY = {"reboot", "screen_on", "mode", "set_clock", "charging", "wifi_sync", "adb_tcp"}


class PanelAuthTests(unittest.TestCase):
    token = TOKEN

    def test_valid_signature_is_accepted(self):
        v = panel_auth.Verifier(self.token)
        h = panel_auth.sign(self.token, "POST", "/api/action", b'{"a":1}')
        self.assertEqual(v.verify("POST", "/api/action", b'{"a":1}', h), (True, "ok"))

    def test_replay_is_rejected(self):
        v = panel_auth.Verifier(self.token)
        h = panel_auth.sign(self.token, "GET", "/api/status", b"")
        self.assertTrue(v.verify("GET", "/api/status", b"", h)[0])
        self.assertEqual(v.verify("GET", "/api/status", b"", h), (False, "replay"))

    def test_tampered_body_path_or_method_is_rejected(self):
        v = panel_auth.Verifier(self.token)
        h = panel_auth.sign(self.token, "POST", "/api/action", b'{"action":"volume_set"}')
        self.assertFalse(v.verify("POST", "/api/action", b'{"action":"poweroff"}', h)[0])
        h = panel_auth.sign(self.token, "POST", "/api/action", b"x")
        self.assertFalse(panel_auth.Verifier(self.token).verify("POST", "/api/other", b"x", h)[0])
        h = panel_auth.sign(self.token, "POST", "/api/action", b"x")
        self.assertFalse(panel_auth.Verifier(self.token).verify("GET", "/api/action", b"x", h)[0])

    def test_wrong_token_and_missing_headers_are_rejected(self):
        v = panel_auth.Verifier(self.token)
        h = panel_auth.sign("00" * 32, "GET", "/api/status", b"")
        self.assertEqual(v.verify("GET", "/api/status", b"", h), (False, "bad signature"))
        self.assertFalse(v.verify("GET", "/api/status", b"", {})[0])

    def test_clock_skew_is_rejected_but_compensable(self):
        v = panel_auth.Verifier(self.token)
        h = panel_auth.sign(self.token, "GET", "/api/status", b"", now=time.time() - 600)
        self.assertEqual(v.verify("GET", "/api/status", b"", h), (False, "clock skew"))
        h = panel_auth.sign(self.token, "GET", "/api/status", b"", now=time.time() - 600 + 600)
        self.assertTrue(v.verify("GET", "/api/status", b"", h)[0])

    def test_fingerprint_does_not_reveal_token(self):
        fp = panel_auth.fingerprint(self.token)
        self.assertEqual(len(fp), 12)
        self.assertNotIn(self.token[:8], fp)


class ArgumentTests(unittest.TestCase):
    def test_arguments_are_validated(self):
        with self.assertRaises(common.ActionError):
            common.int_arg({"level": "1;id"}, "level", 0, 100)
        with self.assertRaises(common.ActionError):
            common.int_arg({"level": 101}, "level", 0, 100)
        with self.assertRaises(common.ActionError):
            common.int_arg({"level": True}, "level", 0, 100)
        with self.assertRaises(common.ActionError):
            common.choice_arg({"kind": "x;id"}, "kind", {"art"})
        with self.assertRaises(common.ActionError):
            common.str_arg({"q": "a\nb"}, "q")
        self.assertEqual(common.int_arg({"level": "42"}, "level", 0, 100), 42)

    def test_pairing_values_are_checked(self):
        with self.assertRaises(common.ActionError):
            pclink.pair("http://evil/;id", TOKEN)
        with self.assertRaises(common.ActionError):
            pclink.pair("http://192.168.1.5:5056", "short")

    def test_pc_action_allow_list_matches_the_agent(self):
        import sys
        sys.path.insert(0, os.path.join(helpers.ROOT, "pc-core"))
        try:
            from mytablet import agent
        finally:
            sys.path.pop(0)
        self.assertTrue(pclink.PC_ACTIONS.issubset(set(agent.ACTIONS)))


class ActionTableTests(unittest.TestCase):
    def test_every_contract_action_is_present(self):
        self.assertEqual(CONTRACT_ACTIONS - set(actions.ACTIONS), set())

    def test_root_flags_match_the_plan(self):
        flagged = {name for name, action in actions.ACTIONS.items() if action.needs_root}
        self.assertEqual(flagged, ROOT_ONLY)

    def test_root_only_actions_refuse_cleanly_without_root(self):
        install_fakes(self, with_root=False)
        for name in ROOT_ONLY:
            with self.assertRaises(common.NeedsRoot, msg=name):
                actions.dispatch({"action": name})
            code, reply = remote.action_response({"action": name})
            self.assertEqual((code, reply["success"], reply["message"]), (400, False, "This needs a rooted tablet."))

    def test_without_root_linux_is_the_proot_one(self):
        install_fakes(self, with_root=False)
        ok, message, data = actions.dispatch({"action": "linux", "op": "status"})
        self.assertTrue(ok)
        self.assertEqual((data["installed"], data["mode"]), (False, "proot"))
        for body in ({"op": "start"}, {"op": "harden"}):
            with self.assertRaises(common.ActionError, msg=body) as caught:
                actions.dispatch(dict(body, action="linux"))
            self.assertNotIsInstance(caught.exception, common.NeedsRoot)
        with self.assertRaisesRegex(common.ActionError, "not installed"):
            actions.dispatch({"action": "run", "argv": ["ls"]})

    def test_unknown_or_malformed_actions_are_refused(self):
        install_fakes(self)
        for body in ({"action": "rm -rf"}, {"action": ["volume"]}, {}, {"action": None}):
            with self.assertRaises(common.ValidationError):
                actions.dispatch(body)

    def test_available_list_hides_root_actions_on_a_stock_tablet(self):
        install_fakes(self, with_root=False)
        names = set(actions.available_names())
        self.assertFalse(names & (ROOT_ONLY))
        self.assertIn("radio", names)
        install_fakes(self, with_root=True)
        self.assertTrue(ROOT_ONLY <= set(actions.available_names()))

    def test_injection_attempts_are_refused(self):
        install_fakes(self, with_root=True)
        for body in ({"action": "radio", "genre": "$(id)"},
                     {"action": "screensaver", "kind": "../../etc/passwd"},
                     {"action": "volume", "level": "80; reboot"},
                     {"action": "alarm_play", "name": "../../etc/passwd"},
                     {"action": "set_clock", "epoch": 1700000000, "zone": "UTC; reboot"},
                     {"action": "run", "argv": "id"},
                     {"action": "linux", "op": "ssh_key", "key": "ssh-rsa AAA; reboot"}):
            with self.assertRaises(common.ActionError, msg=body):
                actions.dispatch(body)


class HttpCase(unittest.TestCase):
    """The real request handler on a throw-away port."""

    handler = server.Handler

    @classmethod
    def setUpClass(cls):
        cls.handler.log_message = lambda self, fmt, *args: None
        cls.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), cls.handler)
        cls.port = cls.httpd.server_address[1]
        cls.original_port = server.PORT
        server.PORT = cls.port
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls):
        server.PORT = cls.original_port
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        self.bridge, self.root = install_fakes(self)
        config.save_config({"token": TOKEN})
        remote.LIMITER.fails.clear()
        remote._verifiers.clear()

    def call(self, method, path, body=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode() or "{}")
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode()
            return exc.code, (json.loads(raw) if raw else {})

    def signed(self, method, path, body=None, token=TOKEN):
        raw = json.dumps(body).encode() if body is not None else b""
        headers = panel_auth.sign(token, method, path, raw)
        if raw:
            headers["Content-Type"] = "application/json"
        return method, path, raw, headers

    def send_signed(self, *args, **kwargs):
        method, path, raw, headers = self.signed(*args, **kwargs)
        req = urllib.request.Request(self.base + path, data=raw or None, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read().decode() or "{}")
            finally:
                exc.close()


class RemoteApiTests(HttpCase):
    def test_ping_is_open_to_the_lan_and_reveals_only_the_fingerprint(self):
        status, data = self.call("GET", "/api/ping")
        self.assertEqual(status, 200)
        self.assertEqual((data["app"], data["version"], data["id"]), ("my-tablet-server", 3, panel_auth.fingerprint(TOKEN)))
        self.assertNotIn(TOKEN, json.dumps(data))
        config.save_config({})
        self.assertIsNone(self.call("GET", "/api/ping")[1]["id"])

    def test_unsigned_requests_are_refused(self):
        self.assertEqual(self.call("GET", "/api/remote/status")[0], 401)
        status, data = self.call("POST", "/api/remote/action", {"action": "volume", "level": 5},
                                 {"Content-Type": "application/json"})
        self.assertEqual(status, 401)
        self.assertEqual(self.bridge.calls, [])

    def test_signed_requests_are_accepted(self):
        status, data = self.send_signed("POST", "/api/remote/action", {"action": "volume", "level": 40})
        self.assertEqual((status, data["success"]), (200, True))
        self.assertIn(("volume", "40"), self.bridge.calls)
        status, data = self.send_signed("GET", "/api/remote/status")
        self.assertEqual(status, 200)
        for key in ("root", "linux", "mode", "screensaver", "cctv", "audio", "version", "app_version", "battery", "memory"):
            self.assertIn(key, data)
        self.assertEqual(data["version"], 3)
        self.assertFalse(data["root"])

    def test_a_replayed_request_is_refused(self):
        method, path, raw, headers = self.signed("POST", "/api/remote/action", {"action": "alarm_list"})
        def send():
            req = urllib.request.Request(self.base + path, data=raw, method=method, headers=headers)
            try:
                return urllib.request.urlopen(req, timeout=10).status
            except urllib.error.HTTPError as exc:
                return exc.code
        self.assertEqual(send(), 200)
        self.assertEqual(send(), 401)

    def test_a_request_signed_for_another_body_or_token_is_refused(self):
        method, path, raw, headers = self.signed("POST", "/api/remote/action", {"action": "volume", "level": 1})
        req = urllib.request.Request(self.base + path, data=json.dumps({"action": "reboot"}).encode(),
                                     method=method, headers=headers)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(req, timeout=10)
        self.assertEqual(caught.exception.code, 401)
        self.assertEqual(self.send_signed("GET", "/api/remote/status", token="00" * 32)[0], 401)

    def test_an_unpaired_tablet_refuses_everything_signed(self):
        config.save_config({})
        self.assertEqual(self.send_signed("GET", "/api/remote/status")[0], 403)

    def test_repeated_failures_lock_the_peer_out(self):
        for _ in range(remote.RATE_LIMIT):
            self.assertEqual(self.send_signed("GET", "/api/remote/status", token="11" * 32)[0], 401)
        self.assertEqual(self.send_signed("GET", "/api/remote/status")[0], 429)

    def test_unknown_and_root_actions_answer_as_json_errors(self):
        status, data = self.send_signed("POST", "/api/remote/action", {"action": "nope"})
        self.assertEqual((status, data["success"]), (400, False))
        status, data = self.send_signed("POST", "/api/remote/action", {"action": "reboot"})
        self.assertEqual((status, data["message"]), (400, "This needs a rooted tablet."))

    def test_the_host_header_is_not_checked_on_the_pc_api(self):
        method, path, raw, headers = self.signed("GET", "/api/remote/status")
        headers["Host"] = "192.168.1.77:5057"
        req = urllib.request.Request(self.base + path, method=method, headers=headers)
        self.assertEqual(urllib.request.urlopen(req, timeout=10).status, 200)


class ForeignPeerHandler(server.Handler):
    """The same handler, but the TCP peer looks like another machine on the LAN."""
    peer = "192.168.1.50"


class PublicPeerHandler(server.Handler):
    peer = "8.8.8.8"


class PeerChecks(unittest.TestCase):
    def test_peer_ranges(self):
        for ok in ("127.0.0.1", "192.168.1.50", "10.1.2.3", "172.16.5.5", "169.254.1.1", "::1", "::ffff:192.168.0.9"):
            self.assertTrue(remote.client_allowed(ok), ok)
        for bad in ("8.8.8.8", "1.1.1.1", "203.0.113.9", "not-an-ip", ""):
            self.assertFalse(remote.client_allowed(bad), bad)
        self.assertTrue(remote.is_loopback("127.0.0.1"))
        self.assertTrue(remote.is_loopback("::ffff:127.0.0.1"))
        self.assertFalse(remote.is_loopback("192.168.1.50"))

    def test_rate_limiter_blocks_after_repeated_failures(self):
        limiter = remote.RateLimiter(limit=3, window=60)
        for _ in range(3):
            self.assertFalse(limiter.blocked("10.0.0.9"))
            limiter.fail("10.0.0.9")
        self.assertTrue(limiter.blocked("10.0.0.9"))
        self.assertFalse(limiter.blocked("10.0.0.10"))

    def test_authenticate_refuses_public_peers_before_looking_at_the_signature(self):
        install_fakes(self)
        config.save_config({"token": TOKEN})
        headers = panel_auth.sign(TOKEN, "GET", "/api/remote/status", b"")
        self.assertEqual(remote.authenticate("8.8.8.8", "GET", "/api/remote/status", b"", headers)[0], 403)
        self.assertEqual(remote.authenticate("192.168.1.9", "GET", "/api/remote/status", b"", headers), (200, None))


class LoopbackGuardTests(HttpCase):
    """Local UI endpoints: Host, session token and a loopback peer. A LAN peer gets nothing of the panel."""

    def setUp(self):
        super().setUp()
        html = urllib.request.urlopen(self.base + "/").read().decode()
        self.session = html.split('name="panel-session" content="')[1].split('"')[0]

    def local(self, method, path, body=None, headers=None):
        h = {"X-Panel-Session": self.session}
        if method == "POST":
            h["Content-Type"] = "application/json"
        h.update(headers or {})
        return self.call(method, path, body, h)

    def test_session_token_is_required_and_injected(self):
        self.assertGreater(len(self.session), 20)
        self.assertEqual(self.call("GET", "/api/tablet")[0], 401)
        self.assertEqual(self.local("GET", "/api/settings")[0], 200)
        self.assertEqual(self.call("POST", "/api/tablet/action", {"action": "volume", "level": 1},
                                   {"Content-Type": "application/json"})[0], 401)

    def test_foreign_host_origin_and_content_type_are_refused(self):
        self.assertEqual(self.local("GET", "/api/settings", headers={"Host": "evil.example:5057"})[0], 403)
        self.assertEqual(self.local("POST", "/api/tablet/action", {"action": "volume", "level": 1},
                                    {"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.local("POST", "/api/tablet/action", {"action": "volume", "level": 1},
                                    {"Content-Type": "text/plain"})[0], 415)

    def test_health_accepts_any_loopback_port_but_not_other_hosts(self):
        self.assertEqual(self.call("GET", "/api/health", headers={"Host": "127.0.0.1:61234"})[0], 200)
        self.assertEqual(self.call("GET", "/api/health", headers={"Host": "192.168.1.5:5057"})[0], 403)

    def test_panel_actions_validate_their_input(self):
        status, data = self.local("POST", "/api/tablet/action", {"action": "volume", "level": "80; reboot"})
        self.assertEqual((status, data["success"]), (400, False))
        status, data = self.local("POST", "/api/tablet/action", {"action": "volume", "level": 80})
        self.assertEqual((status, data["success"]), (200, True))

    def test_no_cors_headers_and_no_source_files(self):
        req = urllib.request.Request(self.base + "/api/settings", headers={"X-Panel-Session": self.session})
        self.assertIsNone(urllib.request.urlopen(req).headers.get("Access-Control-Allow-Origin"))
        self.assertEqual(self.call("GET", "/server.py")[0], 404)


class ForeignPeerTests(HttpCase):
    handler = ForeignPeerHandler

    def test_a_lan_peer_cannot_reach_the_panel_or_health(self):
        self.assertEqual(self.call("GET", "/")[0], 403)
        self.assertEqual(self.call("GET", "/api/health")[0], 403)
        self.assertEqual(self.call("GET", "/api/settings", headers={"X-Panel-Session": "x"})[0], 403)
        self.assertEqual(self.call("POST", "/api/tablet/action", {"action": "volume", "level": 1},
                                   {"Content-Type": "application/json", "X-Panel-Session": "x"})[0], 403)

    def test_a_lan_peer_can_ping_and_use_the_signed_api(self):
        self.assertEqual(self.call("GET", "/api/ping")[0], 200)
        self.assertEqual(self.send_signed("GET", "/api/remote/status")[0], 200)


class PublicPeerTests(HttpCase):
    handler = PublicPeerHandler

    def test_a_public_peer_gets_nothing(self):
        self.assertEqual(self.call("GET", "/api/ping")[0], 403)
        self.assertEqual(self.send_signed("GET", "/api/remote/status")[0], 403)
        self.assertEqual(self.send_signed("POST", "/api/remote/action", {"action": "alarm_list"})[0], 403)
        self.assertEqual(self.bridge.calls, [])


if __name__ == "__main__":
    unittest.main()
