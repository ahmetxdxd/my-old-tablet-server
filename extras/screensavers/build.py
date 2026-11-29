#!/usr/bin/env python3
"""Draws the screensaver videos. Every frame is computed here, so the videos are the project's own (MIT).

Needs numpy, Pillow and ffmpeg. Each video loops without a visible jump, and is H.264 baseline at
1024x576, which the hardware decoders of Android 4.4 tablets play.

    python3 build.py [art|aquarium|fireplace|matrix|dvd ...]
"""

import colorsys
import math
import os
import subprocess
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
W, H, FPS = 1024, 576, 24
TAU = 2 * math.pi


def palette(stops):
    """256 colours through the (position, (r, g, b)) stops."""
    xs = [p for p, _ in stops]
    return np.stack([np.interp(np.linspace(0, 1, 256), xs, [c[i] for _, c in stops]) for i in range(3)], 1).astype(np.uint8)


def art(seconds=24):
    """Slow aurora: sums of sine waves whose phases go round once per loop."""
    x, y = np.meshgrid(np.linspace(0, 1, W // 4), np.linspace(0, 1, H // 4))
    colours = palette([(0, (4, 8, 28)), (.35, (10, 60, 90)), (.6, (30, 170, 140)), (.8, (120, 110, 220)), (1, (250, 190, 220))])
    frames = seconds * FPS
    for n in range(frames):
        t = TAU * n / frames
        v = (np.sin(5 * x + 2 * np.sin(3 * y + t) + t) + np.sin(4 * y + 1.5 * np.sin(4 * x - t) + 1)
             + np.sin(6 * (x + y) / 2 + 2 * np.cos(t)) + np.sin(7 * np.hypot(x - .5 - .2 * np.cos(t), y - .5 - .2 * np.sin(t)) - t)) / 8 + .5
        small = Image.fromarray(colours[(v * 255).clip(0, 255).astype(np.uint8)])
        yield small.resize((W, H), Image.BICUBIC)


def fireplace(seconds=20):
    """The classic cellular fire: heat rises from the bottom row, cools and drifts."""
    rng = np.random.default_rng(7)
    w, h = W // 8, H // 8
    heat = np.zeros((h, w))
    colours = palette([(0, (6, 3, 4)), (.25, (70, 8, 2)), (.5, (200, 60, 5)), (.75, (255, 160, 30)), (1, (255, 245, 190))])
    envelope = np.sin(np.linspace(0, math.pi, w)) ** .6
    cols = np.arange(w)
    kept, frames, overlap = [], seconds * FPS, 2 * FPS
    for n in range(frames + overlap + 80):
        heat[-1] = np.clip(rng.normal(.95, .12, w), 0, 1.1) * envelope
        drift = (cols[None, :] + rng.integers(-1, 2, (h - 1, w))).clip(0, w - 1)
        heat[:-1] = np.take_along_axis(heat[1:], drift, 1) - rng.random((h - 1, w)) * .035
        heat = heat.clip(0, 1.1)
        if n >= 80:
            kept.append(heat.copy())
    for n in range(frames):                       # the first seconds fade in over the tail, so it loops
        frame = kept[n + overlap] if n < frames - overlap else None
        if frame is None:
            k = (n - (frames - overlap)) / overlap
            frame = kept[n + overlap] * (1 - k) + kept[n - (frames - overlap)] * k
        image = Image.fromarray(colours[(frame / 1.1 * 255).astype(np.uint8)])
        yield image.resize((W, H), Image.BICUBIC).filter(ImageFilter.GaussianBlur(6))


def fish(draw, x, y, size, colour, facing, wag):
    tail = size * .55
    dark = tuple(int(c * .7) for c in colour)
    draw.polygon([(x - facing * size * .8, y), (x - facing * (size + tail), y - tail * .7 + wag), (x - facing * (size + tail), y + tail * .7 + wag)], fill=dark)
    draw.polygon([(x - facing * size * .2, y - size * .4), (x + facing * size * .3, y - size * .42), (x - facing * size * .2, y - size * .75)], fill=dark)
    draw.ellipse([x - size, y - size * .5, x + size, y + size * .5], fill=colour)
    for band in (-.25, .2):
        cx = x + facing * size * band
        draw.line([(cx, y - size * .42), (cx, y + size * .42)], fill=(255, 245, 235), width=max(2, int(size * .13)))
    ex = x + facing * size * .66
    draw.ellipse([ex - size * .12, y - size * .2, ex + size * .12, y + size * .04], fill=(255, 255, 255))
    draw.ellipse([ex - size * .05, y - size * .14, ex + size * .05, y - size * .02], fill=(10, 10, 20))


def aquarium(seconds=30):
    rng = np.random.default_rng(3)
    ramp = np.linspace(0, 1, H)[:, None, None]
    water = np.broadcast_to(np.array([24, 120, 170]) * (1 - ramp) + np.array([4, 22, 60]) * ramp, (H, W, 3))
    xs, ys = np.meshgrid(np.arange(W), np.arange(H))
    colours = [(245, 120, 40), (250, 200, 60), (90, 200, 230), (235, 90, 130), (150, 120, 240), (120, 220, 130)]
    shoal = [dict(size=float(rng.uniform(16, 46)), y=float(rng.uniform(70, H - 150)), start=float(rng.random()),
                  laps=int(rng.integers(1, 3)), way=int(rng.choice([-1, 1])), bob=float(rng.random()), colour=colours[i % 6]) for i in range(11)]
    shoal.sort(key=lambda f: f["size"])
    bubbles = [dict(x=float(rng.uniform(30, W - 30)), start=float(rng.random()), r=float(rng.uniform(2, 8)), laps=int(rng.integers(2, 5))) for _ in range(40)]
    weeds = [(int(x), int(rng.uniform(60, 190)), float(rng.random())) for x in np.linspace(20, W - 20, 26)]
    frames = seconds * FPS
    for n in range(frames):
        p = n / frames
        light = (np.sin(xs / 60 + ys / 160 + TAU * p * 2) + np.sin(xs / 37 - ys / 200 - TAU * p * 3)).clip(0, 2) * (1 - ys / H) * 14
        image = Image.fromarray((water + light[..., None]).clip(0, 255).astype(np.uint8))
        draw = ImageDraw.Draw(image)
        for x, tall, phase in weeds:
            points = [(x + math.sin(TAU * (p * 6 + phase) + k / 4) * k * 1.6, H - 22 - tall * k / 14) for k in range(15)]
            draw.line(points, fill=(20, 110 + int(phase * 60), 70), width=9, joint="curve")
        draw.polygon([(0, H), (0, H - 34)] + [(x, H - 30 - 8 * math.sin(x / 70)) for x in range(0, W + 1, 8)] + [(W, H)], fill=(150, 125, 80))
        for f in shoal:
            margin = f["size"] * 2
            way = (f["start"] + p * f["laps"]) % 1
            x = -margin + way * (W + 2 * margin)
            x = x if f["way"] > 0 else W - x
            fish(draw, x, f["y"] + 16 * math.sin(TAU * (p * 4 + f["bob"])), f["size"], f["colour"], f["way"],
                 f["size"] * .18 * math.sin(TAU * (p * 60 + f["bob"])))
        for b in bubbles:
            way = (b["start"] + p * b["laps"]) % 1
            x, y, r = b["x"] + 10 * math.sin(TAU * way * 4), H - 30 - way * H, b["r"]
            draw.ellipse([x - r, y - r, x + r, y + r], outline=(190, 230, 245), width=1)
        yield image


def font(size):
    for name in ("DejaVuSansMono-Bold.ttf", "/usr/share/fonts/TTF/DejaVuSansMono-Bold.ttf",
                 "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            pass
    return ImageFont.load_default(size)


def matrix(seconds=20):
    """Falling code: digits, letters and symbols in columns that each wrap a whole number of times."""
    rng = np.random.default_rng(11)
    cell, cols = 16, W // 16
    rows = H // cell
    glyphs = "0123456789ABCDEF<>[]{}=+*/#$%&"
    face = font(15)
    tiles = []
    for g in glyphs:
        tile = Image.new("L", (cell, cell))
        ImageDraw.Draw(tile).text((3, -1), g, fill=255, font=face)
        tiles.append(np.asarray(tile))
    tiles = np.stack(tiles)
    span = rows + 24
    text = rng.integers(0, len(glyphs), (span, cols))
    start, laps, length = rng.integers(0, span, cols), rng.integers(3, 8, cols), rng.integers(8, 22, cols)
    frames = seconds * FPS
    for n in range(frames):
        head = (start + span * laps * n / frames) % span
        depth = (head[None, :] - np.arange(rows)[:, None]) % span
        glow = np.where(depth < length, 1 - depth / length, 0)
        shown = text[:rows]
        mask = tiles[shown].transpose(0, 2, 1, 3).reshape(rows * cell, cols * cell) / 255
        level = np.kron(glow, np.ones((cell, cell))) * mask
        top = np.kron((depth < 1).astype(float), np.ones((cell, cell))) * mask
        rgb = np.stack([top * 200, level * 220 + top * 35, level * 70 + top * 140], 2)
        frame = np.zeros((H, W, 3), np.uint8)
        frame[:rows * cell, :cols * cell] = rgb.clip(0, 255)
        yield Image.fromarray(frame)


def dvd(seconds=48):
    """A badge that bounces off the edges and changes colour, back where it started at the end."""
    bw, bh = 208, 112
    rx, ry = W - bw, H - bh
    frames = seconds * FPS
    trips_x, trips_y = 4, 7                        # whole round trips per loop
    face, small = font(38), font(20)

    def bounce(trips, n):
        way = (trips * n / frames) % 1
        return 1 - abs(1 - 2 * way)

    for n in range(frames):
        hits = int(2 * trips_x * n / frames) + int(2 * trips_y * n / frames)
        colour = tuple(int(c * 255) for c in colorsys.hsv_to_rgb((hits * .17) % 1, .75, 1))
        image = Image.new("RGB", (W, H), (0, 0, 0))
        draw = ImageDraw.Draw(image)
        x, y = bounce(trips_x, n) * rx, bounce(trips_y, n) * ry
        draw.rounded_rectangle([x, y, x + bw, y + bh], 26, outline=colour, width=5)
        draw.text((x + bw / 2, y + 42), "TABLET", fill=colour, font=face, anchor="mm")
        draw.text((x + bw / 2, y + 80), "MY OLD SERVER", fill=colour, font=small, anchor="mm")
        yield image


VIDEOS = {"art": (art, "aero_art"), "aquarium": (aquarium, "aquarium"), "fireplace": (fireplace, "fireplace"),
          "matrix": (matrix, "matrix"), "dvd": (dvd, "dvd")}


def encode(frames, path):
    command = ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS),
               "-i", "-", "-c:v", "libx264", "-profile:v", "baseline", "-level", "3.1", "-pix_fmt", "yuv420p", "-preset", "slow",
               "-crf", "27", "-maxrate", "1500k", "-bufsize", "3000k", "-movflags", "+faststart", path]
    proc = subprocess.Popen(command, stdin=subprocess.PIPE)
    for frame in frames:
        proc.stdin.write(frame.convert("RGB").tobytes())
    proc.stdin.close()
    if proc.wait():
        sys.exit(f"ffmpeg failed on {path}")


def main():
    for name in sys.argv[1:] or VIDEOS:
        draw, stem = VIDEOS[name]
        path = os.path.join(HERE, stem + ".mp4")
        encode(draw(), path)
        print(f"{path}: {os.path.getsize(path) // 1024} KB")


if __name__ == "__main__":
    main()
