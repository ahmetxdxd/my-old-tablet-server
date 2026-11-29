"""Jarvis, wake word, the voice pipeline, the store installer and the DNS shim.

Run with:  python3 -m unittest discover -s android/server/tests -v
"""

import importlib.util
import os
import shutil
import socket
import stat
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import zipfile

import helpers
from helpers import ROOT, APP, install_fakes

import assistant
import common
import jarvis
import store

try:
    import numpy as np
    import wake
except ImportError:
    np = None


@unittest.skipIf(np is None, "numpy is not installed")
class WakeTests(unittest.TestCase):
    @staticmethod
    def phrase(tones, seed, seconds=0.8, stretch=1.0):
        """A stand-in for speech: a sequence of formant-like tone pairs, with noise and timing variation."""
        rng = np.random.default_rng(seed)
        length = int(16000 * seconds * stretch)
        t = np.arange(length) / 16000.0
        signal = np.zeros(length)
        step = length // len(tones)
        for index, (low, high) in enumerate(tones):
            part = slice(index * step, (index + 1) * step)
            signal[part] = np.sin(2 * np.pi * low * t[part]) + 0.6 * np.sin(2 * np.pi * high * t[part])
        signal = signal * 9000 + rng.normal(0, 150, length)
        return signal.astype(np.int16).tobytes()

    WAKE = [(300, 2200), (700, 1200), (400, 2000), (800, 1400)]
    OTHER = [(900, 3000), (250, 900), (1200, 2600), (500, 700)]

    def model(self):
        return wake.WakeModel([self.phrase(self.WAKE, i, stretch=1 + i * 0.05) for i in range(5)])

    def test_same_phrase_wakes_and_a_different_one_does_not(self):
        model = self.model()
        self.assertTrue(model.matches(self.phrase(self.WAKE, 50, stretch=1.08)))
        self.assertFalse(model.matches(self.phrase(self.OTHER, 51)))

    def test_length_limits_reject_clicks_and_long_speech(self):
        model = self.model()
        self.assertFalse(model.matches(self.phrase(self.WAKE, 1, seconds=0.1)))
        self.assertFalse(model.matches(self.phrase(self.WAKE, 2, seconds=3.0)))

    def test_loudness_does_not_change_the_result(self):
        model = self.model()
        quiet = (np.frombuffer(self.phrase(self.WAKE, 60), dtype=np.int16) * 0.25).astype(np.int16).tobytes()
        self.assertTrue(model.matches(quiet))

    def test_too_few_samples_are_refused(self):
        with self.assertRaises(ValueError):
            wake.WakeModel([self.phrase(self.WAKE, 0)])

    def test_segmenter_cuts_an_utterance_out_of_silence(self):
        silence = (np.random.default_rng(3).normal(0, 40, 16000)).astype(np.int16).tobytes()
        segmenter = wake.Segmenter()
        found = segmenter.feed(silence) + segmenter.feed(self.phrase(self.WAKE, 4)) + segmenter.feed(silence)
        self.assertEqual(len(found), 1)
        self.assertAlmostEqual(len(found[0]) / 2 / 16000, 0.8, delta=0.15)

    def test_segmenter_drops_speech_longer_than_the_limit(self):
        silence = (np.random.default_rng(3).normal(0, 40, 16000)).astype(np.int16).tobytes()
        segmenter = wake.Segmenter()
        found = segmenter.feed(silence) + segmenter.feed(self.phrase(self.WAKE, 4, seconds=5)) + segmenter.feed(silence)
        self.assertEqual(found, [])


class LocalCommandTests(unittest.TestCase):
    def setUp(self):
        self.actions = []

    def reply(self, text):
        status = {"battery": {"percent": 80}, "memory": {"used": 1, "total": 2}}
        weather = {"place": "Paris", "current": {"temp": 21.4, "label": "Clear"}}
        return jarvis.local_command(text, self.actions.append, lambda: status, lambda: weather)

    def test_commands_ignore_case_and_punctuation(self):
        self.assertIn("Paris", self.reply("What's the weather like?"))
        self.assertIsNotNone(self.reply("WHAT TIME IS IT"))
        self.reply("set the volume to 40")
        self.assertEqual(self.actions[-1], {"action": "volume", "level": 40})
        self.reply("Turn off the screen.")
        self.assertEqual(self.actions[-1], {"action": "screen_off"})
        self.reply("stop the radio")
        self.assertEqual(self.actions[-1], {"action": "radio", "genre": "stop"})
        self.reply("play jazz radio")
        self.assertEqual(self.actions[-1], {"action": "radio", "genre": "jazz"})
        self.reply("radio on")
        self.assertEqual(self.actions[-1], {"action": "radio", "genre": "lofi"})
        self.assertIn("Battery 80", self.reply("battery"))

    def test_volume_is_capped(self):
        self.reply("volume 900")
        self.assertEqual(self.actions[-1]["level"], 100)

    def test_ordinary_questions_are_left_to_the_model(self):
        for question in ("When did the Roman Empire fall", "What is the volume of a sphere of radius 3",
                         "Who sang Radio Ga Ga", "How does weather form", "What is the status of the Mars rover"):
            self.assertIsNone(self.reply(question), question)
        self.assertEqual(self.actions, [])


class EnvFileTests(unittest.TestCase):
    def test_updates_keep_other_secrets_and_stay_private(self):
        with open(jarvis.ENV_PATH, "w") as fh:
            fh.write("# comment\nOTHER_SERVICE_TOKEN=abc\nJARVIS_MODEL=old\n")
        jarvis.write_env({"JARVIS_MODEL": "new", "JARVIS_API_KEY": "k"})
        env = jarvis.read_env()
        self.assertEqual((env["OTHER_SERVICE_TOKEN"], env["JARVIS_MODEL"], env["JARVIS_API_KEY"]), ("abc", "new", "k"))
        with open(jarvis.ENV_PATH) as fh:
            self.assertIn("# comment", fh.read())
        self.assertEqual(stat.S_IMODE(os.stat(jarvis.ENV_PATH).st_mode), 0o600)

    def test_bad_keys_are_refused(self):
        with self.assertRaises(ValueError):
            jarvis.set_provider("groq", "short")
        with self.assertRaises(ValueError):
            jarvis.set_provider("nope", "x" * 40)

    def test_no_key_gives_a_clear_error_not_a_crash(self):
        with open(jarvis.ENV_PATH, "w"):
            pass
        with self.assertRaises(jarvis.BrainError):
            jarvis.ask_brain("hello")
        self.assertIsNone(jarvis.transcribe(b"RIFF"))


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.server = assistant

    def test_wav_header_is_valid(self):
        wav = self.server.pcm_to_wav(b"\0\0" * 16000)
        self.assertTrue(wav.startswith(b"RIFF"))
        self.assertIn(b"WAVE", wav[:16])

    def test_unknown_jarvis_action_is_refused(self):
        with self.assertRaises(common.ValidationError):
            self.server.jarvis_action({"action": "rm -rf"})

    def test_sensitivity_is_range_checked(self):
        with self.assertRaises(common.ActionError):
            self.server.jarvis_action({"action": "sensitivity", "value": 99})

    @unittest.skipIf(np is None, "numpy is not installed")
    def test_voice_turn_from_wake_to_reply_and_back_to_idle(self):
        server = self.server
        voice = server.Voice()
        voice._load_wake()
        voice.model = wake.WakeModel([WakeTests.phrase(WakeTests.WAKE, i, stretch=1 + i * 0.05) for i in range(5)])
        voice.segmenter = wake.Segmenter()
        voice.state = "idle"
        opened, heard, spoken = [], [], []
        originals = (server.open_panel, server.jarvis.transcribe, server.jarvis_reply, server.jarvis.speak)
        server.open_panel = lambda: opened.append(1)
        server.jarvis.transcribe = lambda wav, language=None: heard.append(len(wav)) or "hava nasil"
        server.jarvis_reply = lambda text, spoken=False: spoken and "Hava acik."
        server.jarvis.speak = lambda text: spoken.append(text) or None
        silence = b"\0" * 32000
        try:
            voice.feed(silence + WakeTests.phrase(WakeTests.OTHER, 9) + silence)
            self.assertEqual(voice.state, "idle")
            voice.feed(silence + WakeTests.phrase(WakeTests.WAKE, 10) + silence)
            self.assertEqual(voice.state, "listening")
            voice.feed(WakeTests.phrase(WakeTests.OTHER, 11) + silence)
            for _ in range(50):
                if voice.state == "idle":
                    break
                time.sleep(0.05)
            self.assertEqual(voice.state, "idle")
            self.assertTrue(heard)
            self.assertEqual(spoken, ["Hava acik."])
        finally:
            server.open_panel, server.jarvis.transcribe, server.jarvis_reply, server.jarvis.speak = originals

    @unittest.skipIf(np is None, "numpy is not installed")
    def test_voice_gives_up_when_no_command_follows_the_wake_word(self):
        voice = self.server.Voice()
        voice._load_wake()
        voice.segmenter = wake.Segmenter()
        voice.state = "listening"
        voice.deadline = 0
        voice.feed(b"\0" * 3200)
        self.assertEqual(voice.state, "idle")

    def test_weather_labels_cover_common_codes(self):
        import weather
        for code in (0, 2, 3, 45, 61, 71, 80, 95):
            self.assertTrue(weather.weather_label(code))


class StoreTests(unittest.TestCase):
    """The installer with a tiny fake bundle: same code path as on the tablet."""

    def bundle(self, folder, version="1.2.3"):
        src = os.path.join(folder, "src")
        os.makedirs(os.path.join(src, "hermes_cli"))
        with open(os.path.join(src, "hermes_cli", "main.py"), "w") as fh:
            fh.write("print('hi')\n")
        with tarfile.open(os.path.join(folder, f"hermes-agent-{version}.tar.gz"), "w:gz") as tf:
            tf.add(os.path.join(src, "hermes_cli"), arcname="hermes_cli")
        wheels = os.path.join(folder, "wheels")
        os.makedirs(wheels)
        with zipfile.ZipFile(os.path.join(wheels, "demo-1.0-py3-none-any.whl"), "w") as zf:
            zf.writestr("demo/__init__.py", "VALUE = 1\n")
            zf.writestr("demo-1.0.data/purelib/extra.py", "X = 2\n")
            zf.writestr("demo-1.0.data/scripts/run", "#!/bin/sh\n")
        with zipfile.ZipFile(os.path.join(wheels, "pip-1.0-py3-none-any.whl"), "w") as zf:
            zf.writestr("pip/__init__.py", "")
        return folder

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.root = os.path.join(self.tmp, "hermes-agent")
        self.original_bin = store.BIN_DIR
        store.BIN_DIR = os.path.join(self.tmp, "bin")
        self.addCleanup(setattr, store, "BIN_DIR", self.original_bin)

    def test_install_lays_out_program_libraries_and_launcher(self):
        bundle = self.bundle(os.path.join(self.tmp, "b1"))
        result = store.install_hermes(bundle, self.root)
        self.assertEqual(result["version"], "1.2.3")
        self.assertEqual(store.hermes_version(self.root), "1.2.3")
        self.assertTrue(os.path.exists(os.path.join(self.root, "src", "hermes_cli", "main.py")))
        self.assertTrue(os.path.exists(os.path.join(self.root, "deps", "demo", "__init__.py")))
        self.assertTrue(os.path.exists(os.path.join(self.root, "deps", "extra.py")))
        self.assertFalse(os.path.exists(os.path.join(self.root, "deps", "pip")))
        self.assertFalse(os.path.exists(os.path.join(self.root, "deps", "run")))
        launcher = os.path.join(store.BIN_DIR, "hermes")
        self.assertTrue(os.access(launcher, os.X_OK))

    def test_failed_update_keeps_the_working_install(self):
        store.install_hermes(self.bundle(os.path.join(self.tmp, "b1")), self.root)
        broken = os.path.join(self.tmp, "b2")
        os.makedirs(os.path.join(broken, "wheels"))
        with open(os.path.join(broken, "hermes-agent-9.9.9.tar.gz"), "wb") as fh:
            fh.write(b"this is not a tar archive")
        with self.assertRaises(Exception):
            store.install_hermes(broken, self.root)
        self.assertEqual(store.hermes_version(self.root), "1.2.3")

    def test_wheel_cannot_escape_its_folder(self):
        evil = os.path.join(self.tmp, "evil.whl")
        with zipfile.ZipFile(evil, "w") as zf:
            zf.writestr("../../outside.py", "x")
        with self.assertRaises(ValueError):
            store.extract_wheel(evil, os.path.join(self.tmp, "target"))

    def test_download_with_a_wrong_checksum_is_discarded(self):
        source = os.path.join(self.tmp, "file")
        with open(source, "w") as fh:
            fh.write("data")
        dest = os.path.join(self.tmp, "dest")
        with self.assertRaises(ValueError):
            store.fetch("file://" + source, dest, "0" * 64)
        self.assertFalse(os.path.exists(dest))
        self.assertFalse(os.path.exists(dest + ".part"))
        store.fetch("file://" + source, dest, store.sha256_of(source))
        self.assertTrue(os.path.exists(dest))

    def test_catalog_matches_the_files_in_the_repository(self):
        catalog = store.load_catalog()
        ids = [item["id"] for item in catalog["items"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(next(i for i in catalog["items"] if i["id"] == "hermes").get("default"), True)
        for item in catalog["items"]:
            for entry in item["files"]:
                path = os.path.join(ROOT, entry["path"])
                if "sha256" in entry and not (item.get("url") or entry.get("url")):
                    self.assertEqual(store.sha256_of(path), entry["sha256"], entry["path"])
                else:
                    self.assertTrue(item.get("url") or entry.get("url"), entry["path"])  # not in the repository: must have a source


class DnsShimTests(unittest.TestCase):
    """Rootless name resolution: the wire format, offline."""

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("rootless_site", os.path.join(APP, "rootless", "sitecustomize.py"))
        cls.real = (socket.getaddrinfo, socket.gethostbyname, sys.executable, getattr(sys, "getandroidapilevel", None))
        cls.shim = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.shim)
        socket.getaddrinfo, socket.gethostbyname = cls.real[0], cls.real[1]

    def test_numeric_hosts_never_touch_the_network(self):
        info = self.shim.getaddrinfo("127.0.0.1", 80, type=socket.SOCK_STREAM)
        self.assertEqual(info[0][4], ("127.0.0.1", 80))

    def test_localhost_resolves_without_dns(self):
        self.assertEqual(self.shim._resolve("localhost"), ["127.0.0.1"])

    def test_a_record_is_parsed_past_compressed_names(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", 0))
        self.addCleanup(sock.close)
        port = sock.getsockname()[1]

        def answer():
            data, addr = sock.recvfrom(1500)
            reply = data[:2] + b"\x81\x80" + data[4:6] + b"\x00\x02\x00\x00\x00\x00" + data[12:]
            reply += b"\xc0\x0c\x00\x05\x00\x01\x00\x00\x00\x3c\x00\x02\xc0\x0c"  # a CNAME first
            reply += b"\xc0\x0c\x00\x01\x00\x01\x00\x00\x00\x3c\x00\x04\x01\x02\x03\x04"
            sock.sendto(reply, addr)

        thread = threading.Thread(target=answer, daemon=True)
        thread.start()
        real_sendto_port = socket.socket
        class Redirect(real_sendto_port):
            def sendto(self, payload, address):
                return super().sendto(payload, ("127.0.0.1", port))
        socket.socket = Redirect
        try:
            self.assertEqual(self.shim._query("example.com", "192.0.2.53"), ["1.2.3.4"])
        finally:
            socket.socket = real_sendto_port


if __name__ == "__main__":
    unittest.main()
