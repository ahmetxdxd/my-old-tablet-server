"""Small helpers shared by every module of the tablet server: errors, argument checks, files, sockets."""

import re
import socket

ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


class ActionError(ValueError):
    """The request was understood but cannot be carried out (bad argument, missing component, ...)."""


class ValidationError(ValueError):
    """The request itself is malformed."""


class NeedsRoot(ActionError):
    def __init__(self):
        super().__init__("This needs a rooted tablet.")


def read_file(path, default=""):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read().strip()
    except OSError:
        return default


def tail(text, limit=400):
    return ANSI_ESCAPE.sub("", text or "").strip()[-limit:]


def int_arg(body, key, low, high, default=None):
    value = body.get(key, default)
    if isinstance(value, bool):
        raise ActionError(f"{key} must be an integer")
    try:
        value = int(value)
    except (TypeError, ValueError):
        raise ActionError(f"{key} must be an integer")
    if not low <= value <= high:
        raise ActionError(f"{key} must be between {low} and {high}")
    return value


def choice_arg(body, key, allowed):
    value = body.get(key)
    if not isinstance(value, str) or value not in allowed:
        raise ActionError(f"{key} must be one of: {', '.join(sorted(allowed))}")
    return value


def str_arg(body, key, max_length=300, required=True):
    """A single-line text argument without control characters."""
    value = body.get(key)
    if value is None or value == "":
        if required:
            raise ActionError(f"{key} is required")
        return ""
    if not isinstance(value, str):
        raise ActionError(f"{key} must be text")
    value = value.strip()
    if len(value) > max_length or CONTROL_CHARS.search(value):
        raise ActionError(f"{key} is too long or contains control characters")
    if required and not value:
        raise ActionError(f"{key} is required")
    return value


def bool_arg(body, key):
    value = body.get(key)
    if not isinstance(value, bool):
        raise ActionError(f"{key} must be true or false")
    return value


def local_ip():
    """The address the default route uses. Connecting a UDP socket sends nothing."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            sock.connect(("192.0.2.1", 9))
            return sock.getsockname()[0]
        except OSError:
            return None


def port_open(host, port, timeout=0.4):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False
