"""Jarvis, the voice pipeline and the assistant's glue to the rest of the server.

The microphone stream comes from the Android app (port 5058), is cut into utterances, matched
against the owner's wake phrase (wake.py, numpy), transcribed, answered by jarvis.respond and spoken.
"""

import io
import os
import socket
import threading
import time
import wave

import actions
import appstore
import bridge
import config
import jarvis
import status
import weather
from common import ActionError, ValidationError
from config import load_config, save_config

MIC_PORT = 5058
WAKE_DIR = os.path.join(os.path.dirname(config.CONFIG_PATH), "wake")
ENROLL_SAMPLES = 5
COMMAND_WAIT = 6.0    # seconds to start speaking after the wake word
COMMAND_MAX = 10.0


def pcm_to_wav(pcm):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes(pcm)
    return buffer.getvalue()


class Voice:
    """The microphone pipeline. numpy is imported lazily: the panel works fine without it."""

    def __init__(self):
        self.state = "off"     # off | idle | enroll | listening | thinking | speaking
        self.message = ""
        self.wake = None       # the wake module
        self.model = None
        self.segmenter = None
        self.enrolled = []
        self.deadline = 0.0
        self.last_score = None
        self.connected = False
        self.lock = threading.Lock()

    # -- setup -----------------------------------------------------------------------
    def _load_wake(self):
        if self.wake is None:
            try:
                import wake
            except ImportError:
                raise ActionError("numpy is missing. Install the wake word engine from the Store, or on the PC run: tablet panel install")
            self.wake = wake
        return self.wake

    def _sample_paths(self):
        try:
            return sorted(os.path.join(WAKE_DIR, f) for f in os.listdir(WAKE_DIR) if f.endswith(".pcm"))
        except OSError:
            return []

    def _load_model(self):
        paths = self._sample_paths()
        wake = self._load_wake()
        if len(paths) < wake.MIN_SAMPLES:
            self.model = None
            return
        samples = []
        for path in paths:
            with open(path, "rb") as fh:
                samples.append(fh.read())
        self.model = wake.WakeModel(samples)

    def _threshold(self):
        if not self.model:
            return None
        return self.model.threshold * float(load_config().get("wake_sensitivity", 1.0))

    def start(self):
        wake = self._load_wake()
        self._load_model()
        with self.lock:
            self.segmenter = wake.Segmenter()
            self.state = "idle"
            self.message = ""
        threading.Thread(target=self._serve, daemon=True).start()
        ok, out = bridge.send("mic", "on")
        if not ok:
            raise ActionError("Could not start the microphone: " + (out or "the Android app did not answer."))

    def stop(self):
        bridge.send("mic", "off")
        with self.lock:
            self.state = "off"
            self.message = ""

    # -- audio stream ----------------------------------------------------------------
    _serving = False

    def _serve(self):
        if Voice._serving:
            return
        Voice._serving = True
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", MIC_PORT))
        sock.listen(1)
        while True:
            client, _ = sock.accept()
            self.connected = True
            try:
                while True:
                    data = client.recv(3200)
                    if not data:
                        break
                    self.feed(data)
            except OSError:
                pass
            except Exception as exc:  # a bad frame must not end the listener
                print(f"[voice] {type(exc).__name__}: {exc}", flush=True)
            finally:
                self.connected = False
                client.close()

    def feed(self, data):
        with self.lock:
            state = self.state
            segmenter = self.segmenter
        if state in ("off", "thinking", "speaking") or segmenter is None:
            return
        if state == "listening" and time.time() > self.deadline and not segmenter.speech:
            self._finish("I did not hear a command.")
            return
        for utterance in segmenter.feed(data):
            if state == "idle":
                self._check_wake(utterance)
            elif state == "enroll":
                self._add_sample(utterance)
            elif state == "listening":
                self._begin_turn(utterance)
                return

    def _check_wake(self, utterance):
        if not self.model:
            return
        score = self.model.score(utterance)
        self.last_score = None if score == float("inf") else round(score, 2)
        if score <= self._threshold():
            with self.lock:
                self.state = "listening"
                self.message = "Listening…"
                self.deadline = time.time() + COMMAND_WAIT
                self.segmenter = self.wake.Segmenter(max_seconds=COMMAND_MAX, tail_silence=0.9)
            threading.Thread(target=open_panel, daemon=True).start()

    def _add_sample(self, utterance):
        seconds = len(utterance) / 2 / self.wake.RATE
        if not self.wake.MIN_SPEECH <= seconds <= self.wake.MAX_SPEECH:
            self.message = "That was too short or too long. Say it once more."
            return
        self.enrolled.append(utterance)
        self.message = f"Sample {len(self.enrolled)} of {ENROLL_SAMPLES} recorded."
        if len(self.enrolled) >= ENROLL_SAMPLES:
            os.makedirs(WAKE_DIR, mode=0o700, exist_ok=True)
            for path in self._sample_paths():
                os.remove(path)
            for index, sample in enumerate(self.enrolled):
                fd = os.open(os.path.join(WAKE_DIR, f"sample{index}.pcm"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "wb") as fh:
                    fh.write(sample)
            self._load_model()
            self.enrolled = []
            self._set_idle("Wake word learned. Say it to try.")

    def _set_idle(self, message=""):
        with self.lock:
            self.segmenter = self.wake.Segmenter()
            self.state = "idle"
            self.message = message

    def _finish(self, message=""):
        self._set_idle(message)

    def _begin_turn(self, utterance):
        with self.lock:
            self.state = "thinking"
            self.message = "Thinking…"
        threading.Thread(target=self._turn, args=(utterance,), daemon=True).start()

    def _turn(self, utterance):
        try:
            text = jarvis.transcribe(pcm_to_wav(utterance), language=load_config().get("language"))
            if text is None:
                self._finish("Voice commands need an AI key with speech recognition (Settings). You can type here.")
                return
            if not text:
                self._finish("I did not catch that.")
                return
            reply = jarvis_reply(text, spoken=True)
            with self.lock:
                self.state = "speaking"
                self.message = reply
            speaking = jarvis.speak(reply)
            if speaking:
                speaking.join(timeout=120)
            self._finish()
        except jarvis.BrainError as exc:
            self._finish(str(exc))

    # -- enrollment ------------------------------------------------------------------
    def begin_enroll(self):
        if self.state == "off":
            raise ActionError("Turn the microphone on first.")
        with self.lock:
            self.enrolled = []
            self.segmenter = self.wake.Segmenter()
            self.state = "enroll"
            self.message = f"Say your wake phrase, then pause. {ENROLL_SAMPLES} times."

    def cancel_enroll(self):
        self.enrolled = []
        self._set_idle()

    def snapshot(self):
        return {"state": self.state, "message": self.message, "connected": self.connected,
                "noise": round(self.segmenter.noise) if self.segmenter else None,  # ~0 means a dead microphone
                "taught": bool(self._sample_paths()), "last_score": self.last_score, "threshold": self._threshold(),
                "sensitivity": float(load_config().get("wake_sensitivity", 1.0))}


VOICE = Voice()


def open_panel():
    actions.dispatch({"action": "open_panel"})


def _act(body):
    """Jarvis's local commands go through the same action table as the panel and the PC."""
    try:
        ok, message, _data = actions.dispatch(body)
    except (ActionError, ValidationError) as exc:
        raise jarvis.BrainError(str(exc))
    if not ok:
        raise jarvis.BrainError(message)


def jarvis_reply(text, spoken=False):
    return jarvis.respond(text, _act, status.tablet_status, weather.get_weather, spoken)


def jarvis_action(body):
    action = body.get("action")
    cfg = load_config()
    if action == "gateway_start":
        cfg["gateway_autostart"] = True
        save_config(cfg)
        return jarvis.gateway_start()
    if action == "gateway_stop":
        cfg["gateway_autostart"] = False
        save_config(cfg)
        return jarvis.gateway_stop()
    if action == "clear":
        jarvis.clear_history()
        return True, "Conversation cleared."
    if action == "mic_on":
        VOICE.start()
        cfg["mic_enabled"] = True
        save_config(cfg)
        return True, "Microphone on."
    if action == "mic_off":
        VOICE.stop()
        cfg["mic_enabled"] = False
        save_config(cfg)
        return True, "Microphone off."
    if action == "enroll_start":
        VOICE.begin_enroll()
        return True, VOICE.message
    if action == "enroll_cancel":
        VOICE.cancel_enroll()
        return True, "Cancelled."
    if action == "sensitivity":
        value = body.get("value")
        if not isinstance(value, (int, float)) or not 0.8 <= value <= 1.6:
            raise ActionError("sensitivity must be between 0.8 and 1.6")
        cfg["wake_sensitivity"] = value
        save_config(cfg)
        return True, ""
    if action == "speak":
        text = str(body.get("text", ""))[:600].strip()
        if not text:
            raise ActionError("nothing to say")
        return (True, "") if jarvis.speak(text) else (False, "Voice output is not available (edge-tts missing?).")
    raise ValidationError("unknown action")


def jarvis_state():
    cfg = jarvis.brain_config()
    return {"voice": VOICE.snapshot(), "hermes": jarvis.hermes_status(),
            "job": appstore.STORE_JOB.snapshot(), "history": jarvis.load_history()[-30:],
            "provider": jarvis.read_env().get("JARVIS_PROVIDER", "") if cfg["key"] else "", "has_key": bool(cfg["key"]),
            "model": cfg["model"], "speech_recognition": bool(cfg["stt_model"] and cfg["key"])}
