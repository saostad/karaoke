"""ffmpeg helpers: probing, decoding to NumPy, encoding stems."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import numpy as np

AUDIO_EXTS = {".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".opus", ".wma"}
VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v"}
MEDIA_EXTS = AUDIO_EXTS | VIDEO_EXTS


class MediaError(RuntimeError):
    pass


def require_ffmpeg() -> None:
    missing = [b for b in ("ffmpeg", "ffprobe") if shutil.which(b) is None]
    if missing:
        raise MediaError(
            f"{' and '.join(missing)} not found. On a Mac install it with: brew install ffmpeg"
        )


@dataclass
class Probe:
    duration: float
    has_video: bool
    title: str | None
    artist: str | None


def probe(path: Path) -> Probe:
    require_ffmpeg()
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams",
         str(path)],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        raise MediaError(f"Not a readable audio/video file: {path.name}")
    info = json.loads(proc.stdout or "{}")
    streams = info.get("streams", [])
    if not any(s.get("codec_type") == "audio" for s in streams):
        raise MediaError(f"No audio track in {path.name}")
    has_video = any(
        s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")
        for s in streams
    )
    fmt = info.get("format", {})
    tags = {k.lower(): v for k, v in (fmt.get("tags") or {}).items()}
    return Probe(
        duration=float(fmt.get("duration") or 0.0),
        has_video=has_video,
        title=tags.get("title"),
        artist=tags.get("artist") or tags.get("album_artist"),
    )


def decode(path: Path, sample_rate: int, channels: int) -> np.ndarray:
    """Decode any media file to float32 samples shaped (frames, channels)."""
    require_ffmpeg()
    proc = subprocess.run(
        ["ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-vn", "-f", "f32le",
         "-acodec", "pcm_f32le", "-ac", str(channels), "-ar", str(sample_rate), "-"],
        capture_output=True,
    )
    if proc.returncode != 0:
        raise MediaError(f"ffmpeg could not decode {path.name}: "
                         f"{proc.stderr.decode(errors='replace').strip()[-300:]}")
    audio = np.frombuffer(proc.stdout, dtype=np.float32)
    if audio.size == 0:
        raise MediaError(f"{path.name} decoded to empty audio")
    return audio.reshape(-1, channels)


def encode(audio: np.ndarray, sample_rate: int, out: Path, bitrate_kbps: int) -> None:
    """Encode float32 (frames, channels) audio to a file chosen by its extension."""
    require_ffmpeg()
    audio = np.ascontiguousarray(audio, dtype=np.float32)
    channels = 1 if audio.ndim == 1 else audio.shape[1]
    tmp = out.with_name(out.stem + ".part" + out.suffix)
    args = ["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "f32le", "-ar", str(sample_rate),
            "-ac", str(channels), "-i", "-"]
    if out.suffix == ".mp3":
        args += ["-c:a", "libmp3lame", "-b:a", f"{bitrate_kbps}k"]
    proc = subprocess.run(args + [str(tmp)], input=audio.tobytes(), capture_output=True)
    if proc.returncode != 0:
        tmp.unlink(missing_ok=True)
        raise MediaError(f"ffmpeg could not write {out.name}: "
                         f"{proc.stderr.decode(errors='replace').strip()[-300:]}")
    tmp.replace(out)


def has_picture(path: Path) -> bool:
    """True if the file has a video stream or embedded cover art (attached picture)."""
    require_ffmpeg()
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "stream=index",
         "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    return proc.returncode == 0 and bool(proc.stdout.strip())


def _black_bars(src: Path, at_seconds: float) -> str | None:
    """ffmpeg crop filter that removes letterbox bars around at_seconds, or None."""
    proc = subprocess.run(
        ["ffmpeg", "-v", "info", "-nostdin", "-ss", f"{max(0.0, at_seconds):.2f}",
         "-i", str(src), "-map", "0:v:0", "-t", "3",
         "-vf", "cropdetect=limit=24:round=2:reset=0", "-f", "null", "-"],
        capture_output=True, text=True)
    found = re.findall(r"crop=(\d+):(\d+):(\d+):(\d+)", proc.stderr)
    if proc.returncode != 0 or not found:
        return None
    w, h, x, y = map(int, found[-1])
    return f"crop={w}:{h}:{x}:{y}" if w > 16 and h > 16 else None


def thumbnail(src: Path, out: Path, at_seconds: float, width: int) -> None:
    """Write a JPEG still: a representative video frame near at_seconds (black bars cut
    off), or the cover art."""
    require_ffmpeg()
    tmp = out.with_suffix(".tmp.jpg")
    crop = _black_bars(src, at_seconds)
    vf = ",".join(f for f in (crop, "thumbnail=60", f"scale={width}:-2") if f)
    proc = subprocess.run(
        ["ffmpeg", "-v", "error", "-nostdin", "-y", "-ss", f"{max(0.0, at_seconds):.2f}",
         "-i", str(src), "-map", "0:v:0", "-vf", vf,
         "-frames:v", "1", "-q:v", "3", str(tmp)],
        capture_output=True, text=True)
    if proc.returncode != 0 or not tmp.exists() or tmp.stat().st_size == 0:
        tmp.unlink(missing_ok=True)
        raise MediaError(f"ffmpeg could not make a picture from {src.name}: "
                         f"{proc.stderr.strip()[-200:]}")
    tmp.replace(out)
