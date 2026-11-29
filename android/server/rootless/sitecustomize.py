"""
Name resolution for Python running without a chroot on a non-rooted tablet.

Alpine's C library reads the absolute path /etc/resolv.conf, which Android does not have and a
normal app cannot create, so every lookup fails. Python imports this module at startup (it is on
PYTHONPATH in rootless mode only); it replaces socket.getaddrinfo with a small DNS client.
"""

import os
import random
import socket
import struct
import sys

_real_getaddrinfo = socket.getaddrinfo
_SERVERS = [s for s in os.environ.get("TABLET_DNS", "").split(",") if s] + ["1.1.1.1", "8.8.8.8"]
_LOCAL = {"localhost": "127.0.0.1", "ip6-localhost": "127.0.0.1"}


def _is_numeric(host):
    for family in (socket.AF_INET, socket.AF_INET6):
        try:
            socket.inet_pton(family, host)
            return True
        except OSError:
            pass
    return False


def _skip_name(packet, offset):
    while True:
        length = packet[offset]
        if length == 0:
            return offset + 1
        if length & 0xC0:  # compression pointer
            return offset + 2
        offset += length + 1


def _query(host, server):
    ident = random.randint(0, 0xFFFF)
    question = b"".join(bytes([len(p)]) + p for p in host.encode("idna").split(b".")) + b"\0"
    packet = struct.pack(">HHHHHH", ident, 0x0100, 1, 0, 0, 0) + question + struct.pack(">HH", 1, 1)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(3)
        sock.sendto(packet, (server, 53))
        reply = sock.recv(1500)
    rid, flags, qd, an = struct.unpack(">HHHH", reply[:8])
    if rid != ident or flags & 0x000F:
        return []
    offset = 12
    for _ in range(qd):
        offset = _skip_name(reply, offset) + 4
    addresses = []
    for _ in range(an):
        offset = _skip_name(reply, offset)
        rtype, _rclass, _ttl, length = struct.unpack(">HHIH", reply[offset:offset + 10])
        offset += 10
        if rtype == 1 and length == 4:
            addresses.append(socket.inet_ntoa(reply[offset:offset + 4]))
        offset += length
    return addresses


def _resolve(host):
    if host in _LOCAL:
        return [_LOCAL[host]]
    for server in _SERVERS:
        try:
            found = _query(host, server)
            if found:
                return found
        except (OSError, struct.error, IndexError):
            continue
    raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")


def getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    if host is None or (isinstance(host, str) and _is_numeric(host)) or family == socket.AF_INET6:
        return _real_getaddrinfo(host, port, family, type, proto, flags)
    name = host.decode() if isinstance(host, bytes) else host
    numeric_port = socket.getservbyname(port) if isinstance(port, str) and not port.isdigit() else int(port or 0)
    kinds = [(type, proto)] if type else [(socket.SOCK_STREAM, 6), (socket.SOCK_DGRAM, 17)]
    return [(socket.AF_INET, kind, number, "", (address, numeric_port))
            for address in _resolve(name) for kind, number in kinds]


# sys.executable cannot be exec'ed directly here (its loader path /lib/ld-musl-armhf.so.1 does not
# exist), and there is no /bin/sh: subprocess looks for /system/bin/sh when this attribute exists.
if os.environ.get("TABLET_PYTHON_WRAPPER"):
    sys.executable = os.environ["TABLET_PYTHON_WRAPPER"]
if not os.path.exists("/bin/sh"):
    sys.getandroidapilevel = lambda: 19

socket.getaddrinfo = getaddrinfo
socket.gethostbyname = lambda name: _resolve(name)[0] if not _is_numeric(name) else name
