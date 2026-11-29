"""
Jarvis: the tablet's own assistant (runs inside the panel server, no PC needed).

  * Local commands (time, weather, volume, screen, radio, status) always work, even offline.
  * Anything else goes to Hermes Agent when it is installed and has a provider, otherwise straight
    to an OpenAI-compatible chat API. Speech goes to its Whisper-compatible transcription API.
    Credentials live in ~/.hermes/.env (the same file Hermes uses) and never reach the browser.
  * Replies can be spoken with edge-tts through the Android app's media player.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid

import bridge
import store

HERMES_DIR = os.path.expanduser(os.environ.get("HERMES_HOME", "~/.hermes"))
ENV_PATH = os.path.join(HERMES_DIR, ".env")
HISTORY_PATH = os.path.join(HERMES_DIR, "state", "panel_chat.json")

# Presets for the settings screen. Groq covers chat and speech recognition with one key.
PROVIDERS = {
    "groq": {"url": "https://api.groq.com/openai/v1", "model": "llama-3.3-70b-versatile",
             "stt_model": "whisper-large-v3-turbo"},
    "nous": {"url": "https://inference-api.nousresearch.com/v1", "model": "stepfun/step-3.7-flash", "stt_model": ""},
    "openai": {"url": "https://api.openai.com/v1", "model": "gpt-5.1-mini", "stt_model": "whisper-1"},
}
HISTORY_KEEP = 40
CONTEXT_TURNS = 8
VOICE = "en-US-GuyNeural"
SYSTEM_PROMPT = (
    "You are Jarvis, the assistant living on the user's tablet server. Be calm, direct and brief: "
    "your replies are often read aloud, so one to three sentences unless asked for more, with no "
    "markdown. Answer in the user's language. Current time: {now}."
)

_lock = threading.Lock()


# --------------------------------------------------------------------------------------
# Credentials
# --------------------------------------------------------------------------------------
def read_env():
    values = {}
    try:
        with open(ENV_PATH, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    values[key.strip()] = value.strip().strip("'\"")
    except OSError:
        pass
    return values


def write_env(updates):
    """Updates keys in .env in place, leaving every other line (and its secrets) untouched."""
    with _lock:
        os.makedirs(os.path.dirname(ENV_PATH), mode=0o700, exist_ok=True)
        try:
            with open(ENV_PATH, encoding="utf-8") as fh:
                lines = fh.read().splitlines()
        except OSError:
            lines = []
        pending = dict(updates)
        output = []
        for line in lines:
            key = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else None
            if key in pending:
                output.append(f"{key}={pending.pop(key)}")
            else:
                output.append(line)
        output.extend(f"{key}={value}" for key, value in pending.items())
        tmp = ENV_PATH + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("\n".join(output) + "\n")
        os.replace(tmp, ENV_PATH)


def brain_config():
    env = read_env()
    return {"url": env.get("JARVIS_API_URL", "").rstrip("/"), "key": env.get("JARVIS_API_KEY", ""),
            "model": env.get("JARVIS_MODEL", ""), "stt_model": env.get("JARVIS_STT_MODEL", "")}


def set_provider(provider, key, url=""):
    preset = PROVIDERS.get(provider)
    if provider == "custom":
        # Any OpenAI-compatible server: a local model on the PC, a company gateway, ...
        if not re.match(r"^https?://[A-Za-z0-9.\-:/_]{3,200}$", url or ""):
            raise ValueError("the address must look like http://192.168.1.50:8000/v1")
        preset = {"url": url.rstrip("/"), "model": "default", "stt_model": ""}
    if preset is None:
        raise ValueError("unknown provider")
    if not re.match(r"^[\x21-\x7e]{8,300}$", key or ""):
        raise ValueError("that does not look like an API key")
    model, stt_model = _pick_models(preset, key)
    write_env({"JARVIS_PROVIDER": provider, "JARVIS_API_URL": preset["url"], "JARVIS_API_KEY": key,
               "JARVIS_MODEL": model, "JARVIS_STT_MODEL": stt_model})
    configure_hermes()
    return model, stt_model


def _pick_models(preset, key):
    """Model catalogues change, so check the preset against what the service offers today."""
    req = urllib.request.Request(preset["url"] + "/models", headers={
        "Authorization": "Bearer " + key, "User-Agent": "my-tablet-server"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            ids = [m["id"] for m in json.loads(resp.read().decode()).get("data", [])]
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise ValueError("the service rejected this key")
        return preset["model"], preset["stt_model"]
    except (OSError, ValueError, KeyError, TypeError):
        return preset["model"], preset["stt_model"]
    model = preset["model"]
    if model not in ids and preset["model"] == "default" and ids:
        model = ids[0]  # a custom server: whatever it serves
    elif model not in ids:
        chat = [i for i in ids if re.search(r"flash|mini|instant|versatile", i) and not re.search(r"whisper|embed|:batch|audio|tts", i)]
        model = chat[0] if chat else model
    stt_model = preset["stt_model"]
    if stt_model and stt_model not in ids:
        speech = [i for i in ids if "whisper" in i]
        stt_model = speech[0] if speech else ""
    return model, stt_model


# --------------------------------------------------------------------------------------
# Conversation history
# --------------------------------------------------------------------------------------
def load_history():
    try:
        with open(HISTORY_PATH, encoding="utf-8") as fh:
            data = json.load(fh)
            return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _save_history(items):
    os.makedirs(os.path.dirname(HISTORY_PATH), mode=0o700, exist_ok=True)
    tmp = HISTORY_PATH + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(items[-HISTORY_KEEP:], fh, ensure_ascii=False)
    os.replace(tmp, HISTORY_PATH)


def add_history(role, text):
    with _lock:
        items = load_history()
        items.append({"role": role, "text": text, "time": time.time()})
        _save_history(items)


def clear_history():
    with _lock:
        _save_history([])


# --------------------------------------------------------------------------------------
# Brain
# --------------------------------------------------------------------------------------
class BrainError(Exception):
    pass


def ask_brain(text, timeout=45):
    cfg = brain_config()
    if not (cfg["url"] and cfg["key"] and cfg["model"]):
        raise BrainError("No AI key yet. Add one under Settings; local commands still work.")
    messages = [{"role": "system", "content": SYSTEM_PROMPT.format(now=time.strftime("%Y-%m-%d %H:%M"))}]
    for item in load_history()[-CONTEXT_TURNS * 2:]:
        if item.get("role") in ("user", "assistant"):
            messages.append({"role": item["role"], "content": item["text"]})
    messages.append({"role": "user", "content": text})
    body = json.dumps({"model": cfg["model"], "messages": messages, "max_tokens": 500, "temperature": 0.4}).encode()
    req = urllib.request.Request(cfg["url"] + "/chat/completions", data=body, method="POST", headers={
        "Authorization": "Bearer " + cfg["key"], "Content-Type": "application/json", "User-Agent": "my-tablet-server"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode())
        return data["choices"][0]["message"]["content"].strip()
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 402, 403):
            raise BrainError("The AI service rejected the key (invalid or out of credit). Check Settings.")
        raise BrainError(f"The AI service answered with an error ({exc.code}).")
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        raise BrainError("Could not reach the AI service.")


def transcribe(pcm_wav, language=None, timeout=45):
    """Speech to text through a Whisper-compatible API. Returns None when no such API is configured."""
    cfg = brain_config()
    if not (cfg["url"] and cfg["key"] and cfg["stt_model"]):
        return None
    boundary = uuid.uuid4().hex
    parts = [("model", cfg["stt_model"])] + ([("language", language)] if language else [])
    body = b"".join(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
                    for k, v in parts)
    body += (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="speech.wav"\r\n'
             "Content-Type: audio/wav\r\n\r\n").encode() + pcm_wav + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(cfg["url"] + "/audio/transcriptions", data=body, method="POST", headers={
        "Authorization": "Bearer " + cfg["key"], "Content-Type": f"multipart/form-data; boundary={boundary}",
        "User-Agent": "my-tablet-server"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode()).get("text", "").strip()
    except (OSError, ValueError) as exc:
        raise BrainError(f"Speech recognition failed: {exc}")


# --------------------------------------------------------------------------------------
# Hermes Agent
# --------------------------------------------------------------------------------------
HERMES_CONFIG = os.path.join(HERMES_DIR, "config.yaml")
GATEWAY_LOG = os.path.join(HERMES_DIR, "logs", "panel-gateway.log")
HERMES_TIMEOUT = 240  # a full agent turn on a 2013 CPU
GATEWAY_START_TIMEOUT = 180
SPOKEN_TOOLSETS = "web"
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def _run_hermes(*args, timeout=90):
    """stdin is closed on purpose: without it Hermes would wait on a terminal for setup answers."""
    os.makedirs(HERMES_DIR, mode=0o700, exist_ok=True)
    return subprocess.run(store.hermes_argv(*args), env=store.hermes_env(), cwd=HERMES_DIR, text=True,
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)


def _config_value(section, key):
    """Enough YAML to read a top-level section's scalar, without needing a YAML library in the panel."""
    try:
        with open(HERMES_CONFIG, encoding="utf-8") as fh:
            inside = False
            for line in fh:
                if re.match(rf"^{section}:\s*$", line):
                    inside = True
                elif inside and line.strip() and not line.startswith((" ", "\t")):
                    inside = False
                elif inside:
                    found = re.match(rf"^\s+{key}:\s*[\"']?([^\"'#\n]*)", line)
                    if found:
                        return found.group(1).strip()
    except OSError:
        pass
    return ""


def hermes_ready():
    return bool(store.hermes_version() and _config_value("model", "default") and brain_config()["key"])


def hermes_status():
    version = store.hermes_version()
    return {"installed": bool(version), "version": version, "home": HERMES_DIR,
            "provider": _config_value("model", "provider") if version else "",
            "model": _config_value("model", "default") if version else "",
            "ready": hermes_ready(), "gateway": bool(_gateway_pids()), "gateway_ready": _gateway_ready()}


def configure_hermes():
    """Points Hermes at the same service as the panel, so there is only one key to enter."""
    if not store.hermes_version():
        return
    cfg = brain_config()
    if not cfg["key"]:
        return
    write_env({"OPENAI_API_KEY": cfg["key"], "OPENAI_BASE_URL": cfg["url"]})
    for key, value in (("model.provider", "custom"), ("model.base_url", cfg["url"]), ("model.default", cfg["model"])):
        _run_hermes("config", "set", key, value, timeout=90)
    gateway_stop()  # a running one keeps the old settings
    gateway_start()


def _gateway_ready():
    try:
        with open(os.path.join(HERMES_DIR, "gateway_state.json"), encoding="utf-8") as fh:
            return json.load(fh).get("gateway_state") == "running" and bool(_gateway_pids())
    except (OSError, ValueError):
        return False


def wait_for_gateway(timeout=GATEWAY_START_TIMEOUT):
    """`hermes -z` dials the gateway and gives it 60 s to appear; on a 2013 CPU it needs more. Starting
    it first and waiting here is what makes the first question of the day work."""
    gateway_start()
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _gateway_ready():
            return True
        time.sleep(2)
    return False


def ask_hermes(text, spoken=False):
    if not wait_for_gateway():
        raise BrainError("Hermes is still starting. Try again in a minute.")
    # -z skips Hermes' approval prompts. Fine for what the owner types here, but anyone in the room, or
    # a television, can say a sentence: speech never gets tools that act on the device.
    limits = ("-t", SPOKEN_TOOLSETS) if spoken else ()
    try:
        result = _run_hermes(*limits, "-z", text, timeout=HERMES_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise BrainError("Hermes took too long to answer.")
    except OSError as exc:
        raise BrainError(f"Could not start Hermes: {exc}")
    output = ANSI.sub("", result.stdout or "").strip()
    if result.returncode != 0 or not output or output.startswith("Error:") or "did not complete" in output:
        lines = [line for line in output.splitlines() if line.strip()]
        raise BrainError("Hermes could not answer: " + (lines[0][:200] if lines else "no output"))
    return output


def hermes_report(what):
    """`hermes status` / `hermes doctor` output for the panel, with anything key-like masked."""
    if what not in ("status", "doctor"):
        raise ValueError("unknown report")
    try:
        output = _run_hermes(what, timeout=150).stdout
    except (subprocess.TimeoutExpired, OSError) as exc:
        return f"Could not run Hermes: {exc}"
    return re.sub(r"\b(sk-|gsk_|bot\d+:)[A-Za-z0-9_-]{8,}", "<hidden>", ANSI.sub("", output or ""))[-6000:]


def _gateway_pids():
    pids = []
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as fh:
                args = fh.read().split(b"\0")
        except OSError:
            continue
        if b"hermes_cli.main" in args and b"gateway" in args:
            pids.append(int(pid))
    return pids


def gateway_start():
    if not store.hermes_version():
        return False, "Hermes is not installed yet."
    if _gateway_pids():
        return True, "The gateway is already running."
    os.makedirs(os.path.dirname(GATEWAY_LOG), mode=0o700, exist_ok=True)  # also creates HERMES_DIR
    with open(GATEWAY_LOG, "ab") as log:
        subprocess.Popen(store.hermes_argv("gateway", "run"), env=store.hermes_env(), cwd=HERMES_DIR, stdin=subprocess.DEVNULL,
                         stdout=log, stderr=log, start_new_session=True)
    return True, "Gateway started."


def gateway_stop():
    for pid in _gateway_pids():
        try:
            os.kill(pid, 15)
        except OSError:
            pass
    return True, "Gateway stopped."


# --------------------------------------------------------------------------------------
# Local commands: fast, offline, and they never hand tablet control to a language model
# --------------------------------------------------------------------------------------
def _normalize(text):
    return re.sub(r"\s+", " ", text.replace("\u2019", "'").lower()).strip(" .!?,")


# Whole-sentence patterns: "what is the volume of a sphere of radius 3" must reach the model
TIME_RE = re.compile(r"what time is it(?: now)?|what(?:'s| is) the time|tell me the time|time")
WEATHER_RE = re.compile(r"(?:(?:what(?:'s| is)|how(?:'s| is)|show(?: me)?) )?(?:the )?(?:weather|forecast)(?: like)?(?: today| now)?")
VOLUME_RE = re.compile(r"(?:(?:set|change|turn) )?(?:the )?volume(?: to| at)? (\d{1,3})(?: ?%| percent)?")
SCREEN_OFF_RE = re.compile(r"(?:turn )?(?:the )?screen off|turn off the screen")
RADIO_OFF_RE = re.compile(r"(?:stop|turn off)(?: the)? radio|radio off|turn(?: the)? radio off")
RADIO_ON_RE = re.compile(r"(?:(?:play|start|turn on|open) )?(?:the )?(?:(lofi|jazz|rock) )?radio(?: (lofi|jazz|rock))?(?: on)?")
STATUS_RE = re.compile(r"(?:(?:show|what(?:'s| is))(?: me)? (?:the )?)?(?:status|battery(?: level)?)")


def local_command(text, tablet_action, status, weather):
    """Returns a reply when `text` is a built-in command, otherwise None."""
    t = _normalize(text)
    if TIME_RE.fullmatch(t):
        return time.strftime("It's %H:%M.")
    if WEATHER_RE.fullmatch(t):
        w = weather()
        if not w or not w.get("current"):
            return "I can't reach the weather service right now."
        return f"{w.get('place', '')}: {round(w['current']['temp'])} degrees, {w['current']['label']}."
    m = VOLUME_RE.fullmatch(t)
    if m:
        level = min(100, int(m.group(1)))
        tablet_action({"action": "volume", "level": level})
        return f"Volume {level} percent."
    if SCREEN_OFF_RE.fullmatch(t):
        tablet_action({"action": "screen_off"})
        return "Turning the screen off."
    if RADIO_OFF_RE.fullmatch(t):
        tablet_action({"action": "radio", "genre": "stop"})
        return "Radio stopped."
    m = RADIO_ON_RE.fullmatch(t)
    if m:
        genre = m.group(1) or m.group(2) or "lofi"
        tablet_action({"action": "radio", "genre": genre})
        return f"Playing {genre} radio."
    if STATUS_RE.fullmatch(t):
        s = status()
        return f"Battery {s['battery']['percent']} percent, memory {s['memory']['used'] * 100 // max(1, s['memory']['total'])} percent used."
    return None


def respond(text, tablet_action, status, weather, spoken=False):
    """One full turn of conversation: records both sides and returns the reply text."""
    reply = local_command(text, tablet_action, status, weather)
    if reply is None:
        try:
            reply = ask_hermes(text, spoken) if hermes_ready() else ask_brain(text)
        except BrainError as exc:
            add_history("user", text)
            add_history("system", str(exc))
            raise
    add_history("user", text)
    add_history("assistant", reply)
    return reply


# --------------------------------------------------------------------------------------
# Voice output
# --------------------------------------------------------------------------------------
def _synthesize(text, directory, voice):
    """Returns an audio file: the natural online voice when reachable, else the offline one."""
    quiet = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    mp3 = os.path.join(directory, "speech.mp3")
    edge = ["edge-tts"] if shutil.which("edge-tts") else None
    if not edge and store.hermes_version():  # Hermes brings the library along
        edge = [sys.executable, "-m", "edge_tts"]
    if edge:
        try:
            done = subprocess.run([*edge, "--voice", voice, "--text", text, "--write-media", mp3],
                                  timeout=25, env=store.hermes_env(), **quiet).returncode == 0
            if done and os.path.getsize(mp3) > 0:
                return mp3
        except (OSError, subprocess.TimeoutExpired):
            pass
    if shutil.which("espeak-ng"):
        wav = os.path.join(directory, "speech.wav")
        language = voice.split("-")[0]
        if subprocess.run(["espeak-ng", "-v", language, "-w", wav, text], timeout=25, **quiet).returncode == 0:
            return wav
    return None


def player(path):
    """Plays a sound file through the Android app's media player and returns when it has finished.
    (A module attribute so tests, and only tests, can swap it.)"""
    bridge.send("play", path)


def speak(text, voice=VOICE):
    """Speaks in the background through the tablet's audio output. Returns the thread."""
    clean = re.sub(r"[*_`#]", "", text)[:600]

    def work():
        with tempfile.TemporaryDirectory() as tmp:
            path = _synthesize(clean, tmp, voice)
            if path:
                player(path)

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    return thread
