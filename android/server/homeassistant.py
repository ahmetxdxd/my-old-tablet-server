"""Home Assistant over its REST API: entity states for the widget, and toggling lights and switches.

The address and the long-lived token are the Home Assistant tool's settings; the token never leaves the
tablet server (the panel only sees states).
"""

import json
import re
import urllib.error
import urllib.request

from common import ActionError, ValidationError

ENTITY_RE = re.compile(r"^[a-z_]+\.[a-z0-9_]+$")
TOGGLE_DOMAINS = ("light", "switch", "fan", "input_boolean", "automation", "media_player", "cover", "lock")
TIMEOUT = 8


def _settings():
    import tools
    cfg = tools.values("homeassistant", reveal=True)
    url = str(cfg.get("url") or "").rstrip("/")
    if not cfg.get("token") or not re.match(r"^https?://[A-Za-z0-9.\-:\[\]]+(/[\w./-]*)?$", url):
        raise ActionError("Set the Home Assistant address and token in its settings.")
    return url, cfg["token"]


def _call(method, path, payload=None):
    url, token = _settings()
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url + path, data=data, method=method,
                                 headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return json.loads(resp.read().decode() or "null")
    except urllib.error.HTTPError as exc:
        raise ActionError("Home Assistant refused the token." if exc.code == 401 else f"Home Assistant: HTTP {exc.code}")
    except (OSError, ValueError) as exc:
        raise ActionError(f"Home Assistant is not reachable ({type(exc).__name__}).")


def states(entity_ids):
    wanted = [e for e in entity_ids if ENTITY_RE.match(e)][:20]
    out = []
    for entity in wanted:
        try:
            data = _call("GET", "/api/states/" + entity)
        except ActionError as exc:
            if "token" in str(exc) or "reachable" in str(exc) or "address" in str(exc):
                return {"error": str(exc), "entities": []}
            out.append({"id": entity, "state": "unknown", "name": entity})
            continue
        attrs = data.get("attributes") or {}
        out.append({"id": entity, "state": str(data.get("state", "")), "name": attrs.get("friendly_name") or entity,
                    "unit": attrs.get("unit_of_measurement") or "", "toggle": entity.split(".")[0] in TOGGLE_DOMAINS})
    return {"entities": out}


def toggle(entity):
    if not isinstance(entity, str) or not ENTITY_RE.match(entity):
        raise ValidationError("unknown entity")
    domain = entity.split(".")[0]
    if domain not in TOGGLE_DOMAINS:
        raise ActionError(f"{entity} cannot be switched from the panel.")
    service = {"cover": "toggle", "lock": "unlock", "media_player": "media_play_pause"}.get(domain, "toggle")
    _call("POST", f"/api/services/{domain}/{service}", {"entity_id": entity})
    return True, f"{entity}: done."


def test():
    data = _call("GET", "/api/")
    return True, data.get("message", "Connected.") if isinstance(data, dict) else "Connected."
