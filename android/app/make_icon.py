#!/usr/bin/env python3
"""Draws the launcher icon (a blue tile with three level meters) using only the standard library."""
import struct
import sys
import zlib

SIZE = 96


def pixel(x, y):
    radius = 18
    dx = max(radius - x, x - (SIZE - 1 - radius), 0)
    dy = max(radius - y, y - (SIZE - 1 - radius), 0)
    if dx * dx + dy * dy > radius * radius:
        return (0, 0, 0, 0)
    for left, top in ((22, 46), (42, 26), (62, 36)):
        if left <= x < left + 12 and top <= y < 74:
            return (255, 255, 255, 255)
    return (47, 107, 255, 255)


def chunk(tag, data):
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))


rows = b"".join(b"\0" + b"".join(bytes(pixel(x, y)) for x in range(SIZE)) for y in range(SIZE))
png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", SIZE, SIZE, 8, 6, 0, 0, 0))
       + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b""))
with open(sys.argv[1], "wb") as fh:
    fh.write(png)
