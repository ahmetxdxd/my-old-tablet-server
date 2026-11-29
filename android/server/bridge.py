"""Client for the Android app's bridge (127.0.0.1:5059): everything an app process can do and Python cannot.

Wire format: one line "<token> <command> <argument>" in, one line "OK <text>" or "ERR <text>" out.
"""

import os
import socket

HOST, DEFAULT_PORT = "127.0.0.1", 5059
CONNECT_TIMEOUT = 5
DEFAULT_TIMEOUT = 20
PLAY_TIMEOUT = 180   # `play` answers when the audio ends


def _transport(command, argument, timeout):
    token = os.environ.get("TABLET_BRIDGE_TOKEN", "")
    port = int(os.environ.get("TABLET_BRIDGE_PORT") or DEFAULT_PORT)   # only tests move it
    with socket.create_connection((HOST, port), timeout=CONNECT_TIMEOUT) as sock:
        sock.settimeout(timeout)
        sock.sendall(f"{token} {command} {argument}\n".encode())
        return sock.makefile(encoding="utf-8").readline().strip()


# Tests (and nothing else) replace this.
TRANSPORT = _transport


def send(command, argument="", timeout=None):
    """Returns (ok, text). An unreachable app is a normal (False, text) answer, not an exception."""
    argument = str(argument)
    if "\n" in argument or "\r" in argument:
        return False, "Invalid argument."
    wait = timeout or (PLAY_TIMEOUT if command == "play" else DEFAULT_TIMEOUT)
    try:
        reply = TRANSPORT(command, argument, wait)
    except OSError:
        return False, "The Android app is not reachable."
    ok = reply == "OK" or reply.startswith("OK ")
    return ok, reply.partition(" ")[2]
