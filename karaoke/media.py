"""ffmpeg helpers: probing, decoding to NumPy, encoding stems.

Only the ffmpeg program is needed (no ffprobe): the one installed on this computer, or the
copy that ships with the app (imageio-ffmpeg wheel) when there is none.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)

AUDIO_EXTS = {".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".opus", ".wma"}
VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v"}
MEDIA_EXTS = AUDIO_EXTS | VIDEO_EXTS
# ffmpeg's messages are UTF-8 on every system; Windows would otherwise decode them as cp1252.
TEXT = {"text": True, "encoding": "utf-8", "errors": "replace"}

_ffmpeg: str | None = None
_ffmpeg_lock = threading.Lock()


class MediaError(RuntimeError):
    pass


def ffmpeg_exe() -> str:
    """Path of the ffmpeg program to run (found once per process)."""
    global _ffmpeg
    with _ffmpeg_lock:
        if _ffmpeg is None:
            _ffmpeg = shutil.which("ffmpeg") or _bundled_ffmpeg()
            log.info("using ffmpeg", extra={"path": _ffmpeg})
        return _ffmpeg


def _bundled_ffmpeg() -> str:
    """The app's own ffmpeg, copied to a file named ffmpeg[.exe] (yt-dlp needs that name)."""
    try:
        import imageio_ffmpeg

        src = Path(imageio_ffmpeg.get_ffmpeg_exe())
    except Exception as exc:  # missing package or no binary for this platform
        raise MediaError("ffmpeg was not found on this computer and the app's own copy is "
                         "missing. Install ffmpeg (Windows: winget install Gyan.FFmpeg, "
                         "Mac: brew install ffmpeg) and restart the app.") from exc
    from .config import data_dir

    dest = data_dir() / "runtime" / "bin" / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    if not dest.exists() or dest.stat().st_size != src.stat().st_size:
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f"{dest.name}.{os.getpid()}.part")
        shutil.copyfile(src, tmp)
        tmp.chmod(0o755)
        tmp.replace(dest)
    return str(dest)


_subtitles: str | None = None


def ffmpeg_with_subtitles() -> str:
    """An ffmpeg that can draw subtitles into a video (libass): Homebrew's can't, the app's
    own copy can."""
    global _subtitles
    if _subtitles is None:
        for find in (ffmpeg_exe, _bundled_ffmpeg):
            exe = find()
            proc = subprocess.run([exe, "-hide_banner", "-filters"], capture_output=True, **TEXT)
            if re.search(r"^ \S+ +ass ", proc.stdout, re.M):
                _subtitles = exe
                break
        else:
            raise MediaError("no ffmpeg with the ass filter")
        log.info("using ffmpeg for subtitles", extra={"path": _subtitles})
    return _subtitles


def ffmpeg_dir() -> str:
    """Folder of the ffmpeg program, for yt-dlp's ffmpeg_location."""
    return str(Path(ffmpeg_exe()).parent)


@dataclass
class Probe:
    duration: float
    has_video: bool
    title: str | None
    artist: str | None


_DURATION = re.compile(r"^\s*Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", re.M)
_STREAM = re.compile(r"^\s*Stream #\d+:\d+\S*: (Audio|Video|Subtitle|Data|Attachment):(.*)$",
                     re.M)


def _ffmetadata(text: str) -> dict[str, str]:
    """Global tags from ffmpeg's ffmetadata output (keys lower-cased, escapes undone)."""
    tags: dict[str, str] = {}
    logical, buf = [], ""
    for line in text.splitlines():
        if (len(line) - len(line.rstrip("\\"))) % 2:  # odd trailing \ = escaped newline
            buf += line[:-1] + "\n"
            continue
        logical.append(buf + line)
        buf = ""
    for line in logical:
        if not line or line.startswith((";", "#", "[")):
            if line.startswith("["):  # a [STREAM] / [CHAPTER] section: global tags are done
                break
            continue
        key, value, escaped = [], [], False
        target = key
        for ch in line:
            if escaped:
                target.append(ch)
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == "=" and target is key:
                target = value
            else:
                target.append(ch)
        if target is value:
            tags["".join(key).strip().lower()] = "".join(value)
    return tags


def _inspect(path: Path) -> tuple[int, str, str]:
    """Run ffmpeg on a file without writing anything: (exit code, stream info, tags)."""
    proc = subprocess.run(
        [ffmpeg_exe(), "-hide_banner", "-nostdin", "-i", str(path), "-f", "ffmetadata", "-"],
        capture_output=True, **TEXT)
    info = proc.stderr.split("Stream mapping:")[0].split("Output #0")[0]  # the input part only
    return proc.returncode, info, proc.stdout


def probe(path: Path) -> Probe:
    code, info, meta = _inspect(path)
    if code != 0 or "Input #0" not in info:
        raise MediaError(f"Not a readable audio/video file: {path.name}")
    streams = _STREAM.findall(info)
    if not any(kind == "Audio" for kind, _ in streams):
        raise MediaError(f"No audio track in {path.name}")
    has_video = any(kind == "Video" and "(attached pic)" not in rest for kind, rest in streams)
    m = _DURATION.search(info)
    duration = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]) if m else 0.0
    tags = _ffmetadata(meta)
    return Probe(
        duration=duration,
        has_video=has_video,
        title=tags.get("title") or None,
        artist=tags.get("artist") or tags.get("album_artist") or None,
    )


def decode(path: Path, sample_rate: int, channels: int) -> np.ndarray:
    """Decode any media file to float32 samples shaped (frames, channels)."""
    proc = subprocess.run(
        [ffmpeg_exe(), "-v", "error", "-nostdin", "-i", str(path), "-vn", "-f", "f32le",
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
    audio = np.ascontiguousarray(audio, dtype=np.float32)
    channels = 1 if audio.ndim == 1 else audio.shape[1]
    tmp = out.with_name(out.stem + ".part" + out.suffix)
    args = [ffmpeg_exe(), "-v", "error", "-nostdin", "-y", "-f", "f32le", "-ar", str(sample_rate),
            "-ac", str(channels), "-i", "-"]
    if out.suffix == ".mp3":
        args += ["-c:a", "libmp3lame", "-b:a", f"{bitrate_kbps}k"]
    proc = subprocess.run(args + [str(tmp)], input=audio.tobytes(), capture_output=True)
    if proc.returncode != 0:
        tmp.unlink(missing_ok=True)
        raise MediaError(f"ffmpeg could not write {out.name}: "
                         f"{proc.stderr.decode(errors='replace').strip()[-300:]}")
    tmp.replace(out)


def transcode(src: Path, out: Path, bitrate_kbps: int, channels: int) -> None:
    """Encode an audio file again as MP3, at another bitrate and number of channels."""
    tmp = out.with_name(out.stem + ".part" + out.suffix)
    proc = subprocess.run(
        [ffmpeg_exe(), "-v", "error", "-nostdin", "-y", "-i", str(src), "-map", "0:a:0",
         "-ac", str(channels), "-c:a", "libmp3lame", "-b:a", f"{bitrate_kbps}k",
         "-map_metadata", "-1", str(tmp)],
        capture_output=True,
    )
    if proc.returncode != 0:
        tmp.unlink(missing_ok=True)
        raise MediaError(f"ffmpeg could not write {out.name}: "
                         f"{proc.stderr.decode(errors='replace').strip()[-300:]}")
    tmp.replace(out)


def has_picture(path: Path) -> bool:
    """True if the file has a video stream or embedded cover art (attached picture)."""
    code, info, _ = _inspect(path)
    return code == 0 and any(kind == "Video" for kind, _ in _STREAM.findall(info))


_VIDEO = re.compile(r"^\s*(\w+)[^,]*, (\w+)")  # " h264 (Main) (avc1 / 0x...), yuv420p(tv, ..."


def plays_everywhere(path: Path) -> bool:
    """True for 8-bit H.264 in an MP4 file, the one video format every TV, phone and browser
    decodes in hardware. Newer ones (AV1, VP9, HEVC) look the same, but an older TV decodes
    them in software, a few frames a second."""
    code, info, _ = _inspect(path)
    if code != 0:
        raise MediaError(f"Not a readable video file: {path.name}")
    for kind, rest in _STREAM.findall(info):
        if kind == "Video" and "(attached pic)" not in rest:
            m = _VIDEO.match(rest)
            return bool(m) and m[1] == "h264" and m[2] in ("yuv420p", "yuvj420p") \
                and path.suffix.lower() in (".mp4", ".m4v", ".mov")
    raise MediaError(f"No video in {path.name}")


def frame_rate(path: Path) -> float | None:
    """Pictures per second of a video, None if ffmpeg doesn't say."""
    _, info, _ = _inspect(path)
    for kind, rest in _STREAM.findall(info):
        if kind == "Video" and "(attached pic)" not in rest:
            m = re.search(r"([\d.]+) fps", rest)
            return float(m[1]) if m else None
    return None


def length(path: Path) -> float | None:
    """Seconds a file plays, None if ffmpeg doesn't say (pictures, also moving ones)."""
    m = _DURATION.search(_inspect(path)[1])
    return int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]) if m else None


def video_copy(src: Path, out: Path, max_height: int, crf: int,
               seconds: float | None = None) -> None:
    """Write src's picture (no sound: the player has the stems) as a video that plays
    everywhere. A key frame every 2 s at most, so that moving in the song is quick. seconds:
    only the beginning."""
    tmp = out.with_name(f"{out.stem}.{os.getpid()}.part{out.suffix}")
    proc = subprocess.run(
        [ffmpeg_exe(), "-v", "error", "-nostdin", "-y", "-i", str(src), "-map", "0:V:0", "-an",
         "-vf", f"scale=-2:'2*trunc(min({max_height},ih)/2)'", "-c:v", "libx264",
         "-preset", "veryfast", "-crf", str(crf), "-pix_fmt", "yuv420p",
         "-force_key_frames", "expr:gte(t,n_forced*2)", "-movflags", "+faststart",
         *(["-t", f"{seconds:g}"] if seconds else []), str(tmp)],
        capture_output=True, **TEXT)
    if proc.returncode != 0 or not tmp.exists():
        tmp.unlink(missing_ok=True)
        raise MediaError(f"ffmpeg could not convert the video of {src.name}: "
                         f"{proc.stderr.strip()[-300:]}")
    tmp.replace(out)


def still(src: Path, out: Path, max_height: int) -> bool:
    """Write a picture as a JPEG for the background of a song. False if it moves (a GIF) or is
    not a picture but a video: then video_copy can make a looping video of it."""
    from PIL import Image, ImageOps, UnidentifiedImageError

    try:
        with Image.open(src) as im:
            if getattr(im, "is_animated", False):
                return False
            im = ImageOps.exif_transpose(im)  # as the phone was held
            im.thumbnail((max_height * 4, max_height))
            flat = Image.new("RGB", im.size)  # black where it is transparent
            rgba = im.convert("RGBA")
            flat.paste(rgba, mask=rgba.getchannel("A"))
            flat.save(out, "JPEG", quality=88)
            return True
    except UnidentifiedImageError:
        return False
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise MediaError(f"unreadable picture {src.name}: {exc}") from exc


def _black_bars(src: Path, at_seconds: float) -> str | None:
    """ffmpeg crop filter that removes letterbox bars around at_seconds, or None."""
    proc = subprocess.run(
        [ffmpeg_exe(), "-v", "info", "-nostdin", "-ss", f"{max(0.0, at_seconds):.2f}",
         "-i", str(src), "-map", "0:v:0", "-t", "3",
         "-vf", "cropdetect=limit=24:round=2:reset=0", "-f", "null", "-"],
        capture_output=True, **TEXT)
    found = re.findall(r"crop=(\d+):(\d+):(\d+):(\d+)", proc.stderr)
    if proc.returncode != 0 or not found:
        return None
    w, h, x, y = map(int, found[-1])
    return f"crop={w}:{h}:{x}:{y}" if w > 16 and h > 16 else None


def thumbnail(src: Path, out: Path, at_seconds: float, width: int) -> None:
    """Write a JPEG still: a representative video frame near at_seconds (black bars cut
    off), or the cover art."""
    tmp = out.with_suffix(".tmp.jpg")
    crop = _black_bars(src, at_seconds)
    vf = ",".join(f for f in (crop, "thumbnail=60", f"scale={width}:-2") if f)
    proc = subprocess.run(
        [ffmpeg_exe(), "-v", "error", "-nostdin", "-y", "-ss", f"{max(0.0, at_seconds):.2f}",
         "-i", str(src), "-map", "0:v:0", "-vf", vf,
         "-frames:v", "1", "-q:v", "3", str(tmp)],
        capture_output=True, **TEXT)
    if proc.returncode != 0 or not tmp.exists() or tmp.stat().st_size == 0:
        tmp.unlink(missing_ok=True)
        raise MediaError(f"ffmpeg could not make a picture from {src.name}: "
                         f"{proc.stderr.strip()[-200:]}")
    tmp.replace(out)
