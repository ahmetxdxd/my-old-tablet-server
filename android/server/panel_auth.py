"""
Request signing shared by the PC agent (verifier) and the Tablet Control Panel (signer).

The pairing token never travels over the network. Each request carries:
    X-Panel-Time       unix seconds
    X-Panel-Nonce      random, single use
    X-Panel-Signature  HMAC-SHA256(token, METHOD \\n PATH?QUERY \\n TIME \\n NONCE \\n SHA256(body))

The verifier rejects requests outside a short time window, replayed nonces and bad
signatures. Python stdlib only (it must run on a tablet Alpine chroot as well).
"""

import hashlib
import hmac
import secrets
import threading
import time

WINDOW_SECONDS = 60


def fingerprint(token):
    """Short public identifier of a token (lets the tablet recognise 'its' PC without revealing it)."""
    return hashlib.sha256(("fp:" + token).encode()).hexdigest()[:12]


def _message(method, path, ts, nonce, body):
    return "\n".join([method.upper(), path, str(ts), nonce, hashlib.sha256(body).hexdigest()]).encode()


def sign(token, method, path, body=b"", now=None):
    ts = int(now if now is not None else time.time())
    nonce = secrets.token_hex(8)
    sig = hmac.new(token.encode(), _message(method, path, ts, nonce, body), hashlib.sha256).hexdigest()
    return {"X-Panel-Time": str(ts), "X-Panel-Nonce": nonce, "X-Panel-Signature": sig}


class Verifier:
    def __init__(self, token, window=WINDOW_SECONDS):
        self.token = token
        self.window = window
        self._seen = {}
        self._lock = threading.Lock()

    def verify(self, method, path, body, headers):
        """Return (ok, reason). `headers` only needs a .get() method."""
        try:
            ts = int(headers.get("X-Panel-Time", ""))
        except ValueError:
            return False, "bad timestamp"
        nonce = headers.get("X-Panel-Nonce", "")
        sig = headers.get("X-Panel-Signature", "")
        if not nonce or len(nonce) > 64 or not sig:
            return False, "missing signature"

        now = time.time()
        if abs(now - ts) > self.window:
            return False, "clock skew"

        expected = hmac.new(self.token.encode(), _message(method, path, ts, nonce, body), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, sig):
            return False, "bad signature"

        with self._lock:
            for key in [k for k, exp in self._seen.items() if exp < now]:
                del self._seen[key]
            if nonce in self._seen:
                return False, "replay"
            self._seen[nonce] = now + self.window * 2
        return True, "ok"


# --------------------------------------------------------------------------------------
# Pairing by code: the PC shows 6 digits, the tablet types them, the token travels sealed.
#
#   tablet -> PC   {"nonce": n1, "proof": HMAC(key(code, n1), "claim")}
#   PC -> tablet   {"nonce": n2, "box": token XOR stream(key(code, n1+n2)), "mac": HMAC(key, box)}
#
# key() is PBKDF2 so that someone recording the Wi-Fi traffic needs hours, not seconds, to try all
# million codes; the code also expires after a few minutes and after a handful of wrong guesses.
# --------------------------------------------------------------------------------------
CLAIM_ROUNDS = 40000


def new_nonce():
    return secrets.token_hex(16)


def _claim_key(code, salt):
    return hashlib.pbkdf2_hmac("sha256", str(code).encode(), ("mts-pair:" + salt).encode(), CLAIM_ROUNDS)


def claim_proof(code, nonce):
    return hmac.new(_claim_key(code, nonce), b"claim", hashlib.sha256).hexdigest()


def _stream(key, length):
    out, counter = b"", 0
    while len(out) < length:
        out += hmac.new(key, b"stream" + counter.to_bytes(4, "big"), hashlib.sha256).digest()
        counter += 1
    return out[:length]


def claim_seal(code, nonce1, token):
    """PC side: the reply that carries the token."""
    nonce2 = new_nonce()
    key = _claim_key(code, nonce1 + nonce2)
    raw = token.encode()
    box = bytes(a ^ b for a, b in zip(raw, _stream(key, len(raw)))).hex()
    return {"nonce": nonce2, "box": box, "mac": hmac.new(key, bytes.fromhex(box), hashlib.sha256).hexdigest()}


def claim_open(code, nonce1, reply):
    """Tablet side: the token from the PC's reply. Raises ValueError when anything does not match."""
    try:
        nonce2, box = str(reply["nonce"]), bytes.fromhex(str(reply["box"]))
        mac = str(reply["mac"])
    except (KeyError, ValueError, TypeError):
        raise ValueError("the PC sent an unexpected answer")
    key = _claim_key(code, nonce1 + nonce2)
    if not hmac.compare_digest(hmac.new(key, box, hashlib.sha256).hexdigest(), mac):
        raise ValueError("the answer does not match the code")
    token = bytes(a ^ b for a, b in zip(box, _stream(key, len(box)))).decode("ascii", errors="replace")
    if len(token) != 64 or any(c not in "0123456789abcdef" for c in token):
        raise ValueError("the PC sent a malformed token")
    return token


def claim_check(code, nonce, proof):
    """PC side: does the tablet know the code?"""
    return isinstance(proof, str) and hmac.compare_digest(claim_proof(code, nonce), proof)
