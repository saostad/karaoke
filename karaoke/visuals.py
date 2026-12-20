"""Backgrounds that move with the music.

The server measures how loud each pitch range of a song is, about 30 times a second, once per
song (`measure`). The player (static/visuals.js, WebGL) and the exported videos (`draw` here,
NumPy) draw the same pictures from it. So a TV has no sound to analyse, and the picture is the
same at the same moment of the song, wherever it is shown.

Music and voice are measured separately and put together with the volume of the singer, so the
picture moves with what is really heard.

`python -m karaoke.visuals` writes the pictures of one song to stdout, for ffmpeg. It is a process
of its own: in the server, drawing would hold up a song that is playing at the same time.
"""

from __future__ import annotations

import errno
import json
import os
import struct
import sys
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

import numpy as np

from . import media

STYLES = ("aurora", "glow", "pulse", "stars")

# The file with the levels: MAGIC, then (fps, bands, frames), then one byte per band for each
# frame of the music, then the same of the voice: 0 = FLOOR dB or less, 255 = 0 dB.
MAGIC = b"KLV1"
HEADER = struct.Struct("<4sHHI")
FPS = 30
BANDS = 32
FLOOR = -60.0
RATE = 24000  # Hz, enough for the highest band
WINDOW = 2048  # samples per measurement
LOWEST, HIGHEST = 45.0, 11000.0  # Hz
FALL = 48.0 / FPS  # dB per frame: up at once with a beat, down slowly

BACKGROUND = (15, 11, 26)  # style.css --bg


def _loudness(path: Path) -> np.ndarray:
    """Power of each band, (frames, BANDS)."""
    sound = media.decode(path, RATE, 1)[:, 0]
    hop = RATE // FPS
    frames = max(1, len(sound) // hop)
    sound = np.pad(sound, (WINDOW // 2, WINDOW))
    window = np.hanning(WINDOW).astype(np.float32)
    freqs = np.fft.rfftfreq(WINDOW, 1 / RATE)
    edges = np.geomspace(LOWEST, HIGHEST, BANDS + 1)
    centers = np.sqrt(edges[:-1] * edges[1:])
    weights = np.zeros((len(freqs), BANDS), np.float32)
    for b in range(BANDS):
        weights[(freqs >= edges[b]) & (freqs < edges[b + 1]), b] = 1
        if not weights[:, b].any():  # narrower than one step of the measurement
            weights[np.abs(freqs - centers[b]).argmin(), b] = 1
    out = np.empty((frames, BANDS), np.float32)
    for at in range(0, frames, 512):  # in parts, for little memory
        pos = np.arange(at, min(at + 512, frames))
        part = sound[pos[:, None] * hop + np.arange(WINDOW)] * window
        out[pos] = np.abs(np.fft.rfft(part)) ** 2 @ weights
    return out


def measure(instrumental: Path, vocals: Path) -> bytes:
    """The levels of a song. 0 dB is as loud as the loudest moments of the song's own music in
    that band, so quiet recordings and high notes move as much as a bass drum."""
    music, voice = _loudness(instrumental), _loudness(vocals)
    frames = max(len(music), len(voice))
    music, voice = (np.pad(x, ((0, frames - len(x)), (0, 0))) for x in (music, voice))
    both = music + voice
    loud = np.percentile(both, 98, axis=0)
    # A band with hardly any sound in this song stays low.
    loud = np.maximum(loud, loud.max() * 1e-5) + 1e-9
    packed = []
    for power in (music, voice):
        db = 10 * np.log10(power / loud + 1e-12)
        for k in range(1, frames):
            np.maximum(db[k], db[k - 1] - FALL, out=db[k])
        packed.append(np.clip(np.round((1 - db / FLOOR) * 255), 0, 255).astype(np.uint8))
    return HEADER.pack(MAGIC, FPS, BANDS, frames) + packed[0].tobytes() + packed[1].tobytes()


def mood(data: bytes) -> dict[str, int] | None:
    """Compact audio vibe profile from a song's levels.bin for mood-matched DJ transitions.

    Keys: e=energy, b=bass, p=percussive punch, h=brightness, v=vocal density (all 0..100),
    t=estimated tempo in BPM (65..165), r=beat rhythm strength (0..100).
    """
    if len(data) < HEADER.size:
        return None
    magic, fps, bands, frames = HEADER.unpack_from(data)
    if magic != MAGIC or fps <= 0 or bands <= 0 or frames < fps:
        return None
    need = HEADER.size + 2 * frames * bands
    if len(data) < need:
        return None
    raw = np.frombuffer(data, np.uint8, 2 * frames * bands, HEADER.size)
    music, voice = raw.reshape(2, frames, bands).astype(np.float32) / 255.0
    # Ignore quiet intro/outro tails when the song is long enough.
    trim = frames // 10 if frames >= fps * 10 else 0
    m = music[trim:frames - trim] if trim else music
    v = voice[trim:frames - trim] if trim else voice
    low_end = max(1, min(7, bands))
    mid_end = max(1, min(12, bands))
    hi_start = min(bands - 1, max(0, (bands * 18) // 32))
    energy = float(np.mean(m))
    bass = float(np.mean(m[:, :low_end]))
    bright = float(np.mean(m[:, hi_start:]))
    vocal = float(np.mean(np.max(v, axis=1) > 0.25))
    low = np.mean(m[:, :mid_end], axis=1)
    flux = np.maximum(0.0, np.diff(low)) if len(low) > 1 else np.zeros(1, np.float32)
    punch = float(np.mean(flux) * 18.0)
    # Tempo & rhythmic steadiness from autocorrelation of low-mid onset flux (65..165 BPM).
    flux_c = flux - float(np.mean(flux))
    bpm, rhythm = 100, 0.0
    min_lag = max(1, int(round(fps * 60.0 / 165.0)))
    max_lag = min(len(flux_c) - 1, int(round(fps * 60.0 / 65.0)))
    if max_lag > min_lag:
        ac = np.correlate(flux_c, flux_c, mode="full")[len(flux_c) - 1:]
        if ac[0] > 1e-6:
            seg = ac[min_lag:max_lag + 1]
            best_lag = min_lag + int(np.argmax(seg))
            bpm = round(fps * 60.0 / best_lag)
            rhythm = float(max(0.0, seg.max() / ac[0]))
    def _clamp(x: float) -> int:
        return max(0, min(100, round(x * 100)))

    return {
        "e": _clamp(energy), "b": _clamp(bass), "p": _clamp(punch),
        "h": _clamp(bright), "v": _clamp(vocal), "t": max(65, min(165, bpm)),
        "r": _clamp(rhythm),
    }


@dataclass(frozen=True)
class Scene:
    """What a style draws at one moment."""

    levels: np.ndarray  # per band, 0 (silent) .. about 1 (loud)
    groups: np.ndarray  # for 4 groups of bands, from low to high, without sudden jumps
    beat: float  # the lowest bands: drums and bass
    flow: float  # how far things have moved: faster while the music is loud


class Levels:
    """The levels of a song at any time. The same as Levels in static/visuals.js."""

    QUIETEST = -36.0  # dB shown as 0
    SWELL = 5  # frames before and after a moment

    def __init__(self, data: bytes, singer: float, strength: float = 1.0):
        magic, self.fps, self.bands, self.frames = HEADER.unpack_from(data)
        if magic != MAGIC:
            raise ValueError("not a file with sound levels")
        size = self.bands * self.frames
        raw = np.frombuffer(data, np.uint8, 2 * size, HEADER.size)
        self.music, self.voice = raw.reshape(2, self.frames, self.bands)
        self.singer, self.strength = singer, strength
        loud = self.music.mean(axis=1) / 255
        self.moved = np.cumsum(0.25 + 1.5 * loud ** 2) / self.fps

    def _frame(self, k: int) -> np.ndarray:
        k = min(max(k, 0), self.frames - 1)
        power = sum(gain * 10 ** ((x[k] / 255 - 1) * -FLOOR / 10)
                    for x, gain in ((self.music, 1.0), (self.voice, self.singer ** 2)))
        db = 10 * np.log10(power + 1e-9)
        return np.clip(1 - db / self.QUIETEST, 0, 1.15) * self.strength

    def at(self, t: float) -> Scene:
        k = int(np.floor(t * self.fps))
        part = t * self.fps - k
        levels = self._frame(k) * (1 - part) + self._frame(k + 1) * part
        wide = np.concatenate((levels[:1], levels, levels[-1:]))
        levels = wide[:-2] * 0.25 + levels * 0.5 + wide[2:] * 0.25  # no lonely spikes
        last = self.frames - 1
        a, b = (self.moved[min(max(x, 0), last)] for x in (k, k + 1))
        # The average around this moment, also of what comes next: it swells with the music
        # instead of running after it.
        near = range(k - self.SWELL + 1, k + self.SWELL + 1)
        weights = [1 + np.cos(np.pi * (x - t * self.fps) / self.SWELL) for x in near]
        swell = sum(w * self._frame(x) for w, x in zip(weights, near, strict=True)) / sum(weights)
        return Scene(levels, swell.reshape(4, -1).mean(axis=1), float(levels[:5].mean()),
                     float(a * (1 - part) + b * part))


# ---------- drawing ----------
# Coordinates: y from -1 (bottom) to 1, x from -width/height to width/height. Every style adds up
# light per pixel, and the last step turns light into colours as a photo does: the brighter it
# is, the less more light changes it. static/visuals.js has the same formulas.

PURPLE, PINK, BLUE, VIOLET = ((0.50, 0.16, 1.0), (1.0, 0.20, 0.62), (0.12, 0.52, 1.0),
                              (0.30, 0.22, 1.0))
STARS = 600


def star_table() -> np.ndarray:
    """(x, y, z, colour) of each star, 0..1. Not from a library: the page makes the same ones."""
    out, seed = [], 7
    for _ in range(STARS * 4):
        seed = seed * 48271 % 2147483647
        out.append(seed / 2147483647)
    return np.array(out).reshape(STARS, 4)


class Canvas:
    """Draws the pictures of one size. What is the same in all of them is worked out once."""

    STEPS = 2048  # in tables of a formula

    def __init__(self, width: int, height: int, style: str, brightness: float):
        if style not in STYLES:
            raise ValueError(f"unknown style {style}")
        self.width, self.height = width, height
        self.aspect = width / height
        self.x = (((np.arange(width) + 0.5) / width * 2 - 1) * self.aspect).astype(np.float32)
        self.y = (1 - (np.arange(height) + 0.5) / height * 2).astype(np.float32)[:, None]
        getattr(self, f"_prepare_{style}")()
        self._light = getattr(self, f"_{style}")
        back = np.array(BACKGROUND, np.float32)
        light = np.linspace(0, 8, 4096, dtype=np.float32)[:, None]
        self.colors = np.round(255 - (255 - back) * np.exp(-light * 2.5 * brightness)
                               ).astype(np.uint8)

    def draw(self, scene: Scene) -> np.ndarray:
        """The picture of a scene, (height, width, 3) bytes."""
        out = np.empty((self.height, self.width, 3), np.uint8)
        for c, light in enumerate(self._light(scene)):
            step = np.minimum(light * (4095 / 8) + 0.5, 4095).astype(np.int16)
            out[..., c] = self.colors[:, c][step]
        return out

    @staticmethod
    def _mix(parts) -> list[np.ndarray]:
        """Light of each colour, from [(light, colour), ...]."""
        return [sum(light * color[c] for light, color in parts) for c in range(3)]

    # Each style only follows how loud the music is over about a third of a second (groups)
    # and flow, the way through the song (faster while it is loud): both change smoothly.

    # Northern lights: curtains of light that wave, each brighter with its part of the music.
    def _prepare_aurora(self) -> None:
        pass

    def _aurora(self, scene: Scene):
        parts = []
        for i, (color, level) in enumerate(zip((BLUE, PURPLE, PINK), scene.groups[:3],
                                               strict=True)):
            s = scene.flow * (0.22 + 0.05 * i)
            base = -0.25 + 0.22 * i + 0.18 * np.sin(self.x * (0.9 + 0.25 * i) + s + i * 2.3) \
                + 0.08 * np.sin(self.x * 2.1 - s * 1.3 + i)
            d = self.y - base
            glow = np.where(d > 0, np.exp(-np.maximum(d, 0) * (2.2 - 0.9 * level)),
                            np.exp(np.minimum(d, 0) * 14))
            rays = 0.75 + 0.25 * np.sin(self.x * 9 + np.sin(self.x * 3 + s * 2) * 1.5 + i * 4)
            parts.append((glow * rays * np.float32(0.18 + 0.9 * level), color))
        return self._mix(parts)

    # Big soft lights that drift about, larger and brighter with their part of the music.
    def _prepare_glow(self) -> None:
        pass

    def _glow(self, scene: Scene):
        g, s, parts = scene.groups, scene.flow * 0.16, []
        for i, (level, color) in enumerate(zip((*g, (g[0] + g[2]) / 2),
                                               (PURPLE, PINK, BLUE, VIOLET, PINK), strict=True)):
            ax = np.sin(s * (0.7 + 0.13 * i) + i * 1.9) * 0.75 * self.aspect
            ay = np.sin(s * (0.53 + 0.11 * i) + i * 2.7) * 0.6
            r = 0.35 + 0.25 * level
            d = (self.x - ax) ** 2 + (self.y - ay) ** 2
            parts.append((np.exp(-d / r ** 2) * np.float32(0.25 + 0.85 * level), color))
        return self._mix(parts)

    # Soft rings flowing out of a light in the middle, quicker and brighter when it is loud.
    def _prepare_pulse(self) -> None:
        self.r = np.hypot(self.x * 0.85, self.y).astype(np.float32)
        self.side = np.clip(0.5 + self.x / self.aspect * 0.5, 0, 1).astype(np.float32)
        self.away = (np.exp(-self.r * 0.9) * (1 - np.exp(-self.r ** 2 * 40))).astype(np.float32)

    def _pulse(self, scene: Scene):
        loud = float(np.mean(scene.groups))
        wave = 0.5 + 0.5 * np.cos((self.r * 3.2 - scene.flow * 0.55) * 2 * np.pi)
        rings = wave ** 6 * self.away * np.float32(0.25 + 1.1 * loud)
        core = np.exp(-self.r ** 2 * 5) * np.float32(0.15 + 0.9 * scene.groups[0])
        return self._mix([(rings * (1 - self.side), BLUE), (rings * self.side, PINK),
                          (core + rings * 0.3, PURPLE)])

    # Flying through stars, faster while the music is loud, past clouds that light up.
    def _prepare_stars(self) -> None:
        self.stars = star_table()
        clouds = []
        for cx, cy, wide, color in ((-0.95, -0.25, 1.1, PURPLE), (0.95, 0.30, 1.0, BLUE),
                                    (0.1, -0.75, 0.9, PINK)):
            d = ((self.x - cx) / 1.35) ** 2 + (self.y - cy) ** 2
            clouds.append((np.exp(-d / wide ** 2 * 3).astype(np.float32), color))
        self.clouds = clouds

    def _stars(self, scene: Scene):
        power = (scene.groups[0], scene.groups[2], scene.groups[1])
        light = np.stack(self._mix([(cloud * np.float32(0.10 + 0.55 * p), color)
                                    for (cloud, color), p in zip(self.clouds, power,
                                                                 strict=True)]))
        x, y, z, tint = self.stars.T
        z = 1 - (z + scene.flow * 0.09) % 1  # 1 = far away, 0 = here
        px, py = (x * 2 - 1) * self.aspect / (z + 0.08), (y * 2 - 1) / (z + 0.08)
        size = (0.0035 + 0.007 * (1 - z) ** 3) * (1 + 0.6 * scene.beat)
        bright = np.minimum(1, (1 - z) * 2.2) * np.minimum(1, z * 12) * (0.7 + 0.8 * scene.beat)
        reach = np.ceil(size * 3 * self.height / 2).astype(int) + 1
        col = ((px / self.aspect + 1) * self.width / 2).astype(int)
        row = ((1 - py) * self.height / 2).astype(int)
        for k in np.flatnonzero((col >= 0) & (col < self.width) & (row >= 0)
                                & (row < self.height)):
            n = reach[k]
            rows = slice(max(0, row[k] - n), row[k] + n + 1)
            cols = slice(max(0, col[k] - n), col[k] + n + 1)
            d = (self.x[cols] - px[k]) ** 2 + (self.y[rows] - py[k]) ** 2
            spot = bright[k] * np.exp(-d / size[k] ** 2)
            for c in range(3):
                light[c][rows, cols] += spot * (0.75 + 0.25 * (BLUE, PINK)[int(tint[k] * 2)][c])
        return light


# ---------- for exported videos ----------
def command(levels: Path, style: str, width: int, height: int, fps: float, duration: float,
            singer: float, strength: float, brightness: float) -> list[str]:
    """The program that writes the pictures of a whole song, as raw RGB, to its stdout."""
    job = {"levels": str(levels), "style": style, "width": width, "height": height, "fps": fps,
           "duration": duration, "singer": singer, "strength": strength,
           "brightness": brightness}
    return [sys.executable, "-m", "karaoke.visuals", json.dumps(job)]


def environment() -> dict[str, str]:
    """For that program: it finds this copy of the app wherever it is installed."""
    code = str(Path(__file__).resolve().parent.parent)
    paths = [code, *filter(None, os.environ.get("PYTHONPATH", "").split(os.pathsep))]
    return os.environ | {"PYTHONUTF8": "1", "PYTHONPATH": os.pathsep.join(dict.fromkeys(paths))}


def write_pictures(job: dict, out: BinaryIO) -> None:
    levels = Levels(Path(job["levels"]).read_bytes(), job["singer"], job["strength"])
    canvas = Canvas(job["width"], job["height"], job["style"], job["brightness"])
    count = int(np.ceil(job["duration"] * job["fps"])) + 1
    # Several pictures at once (NumPy lets threads run side by side), half of the processor at
    # most: the rest is ffmpeg's, and a song may be playing.
    threads = max(1, min(6, (os.cpu_count() or 2) // 2))
    with ThreadPoolExecutor(threads) as pool:
        waiting: deque = deque()
        for k in range(count):
            waiting.append(pool.submit(lambda t: canvas.draw(levels.at(t)), k / job["fps"]))
            if len(waiting) > 2 * threads:
                out.write(waiting.popleft().result().data)
        for picture in waiting:
            out.write(picture.result().data)


if __name__ == "__main__":
    try:
        write_pictures(json.loads(sys.argv[1]), sys.stdout.buffer)
        sys.stdout.buffer.flush()
    except (BrokenPipeError, OSError) as exc:
        # ffmpeg ended first: cancelled, failed (export.py reports why) or it has enough.
        if not isinstance(exc, BrokenPipeError) and exc.errno != errno.EINVAL:  # Windows' EPIPE
            raise
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())  # nothing left to flush
