"""Make a video file of a song that plays anywhere, without Karaoke: the picture, the music with
as much of the singer as was chosen, and the lyrics drawn in (screens.py).

ffmpeg does the work in one pass, in its own process with low priority so that a song playing at
the same time doesn't stutter. `Exporter` makes one video at a time. Jobs are rows in the
database, so a page can be closed while a video is made, and a restart starts it again.
"""

from __future__ import annotations

import logging
import os
import subprocess
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import media, screens, visuals
from .lyrics import Lyrics

log = logging.getLogger(__name__)

FONTS = Path(__file__).parent / "fonts"
BACKGROUND = visuals.BACKGROUND
GLOW = (59, 29, 110)  # ... and the light at the bottom of the player (.stage)


class ExportError(Exception):
    """Failure with a message that is safe to show to the user."""


@dataclass(frozen=True)
class Job:
    """Everything one video is made from."""

    title: str
    artist: str
    duration: float
    # What is behind the lyrics: a video, a picture, an animation (style and levels, see
    # visuals.py), or none of them: a plain background.
    video: Path | None
    loop: bool  # the video starts again until the song ends
    picture: Path | None
    blur: bool  # the picture is the song's cover, too small to show as it is
    style: str | None
    levels: Path | None
    instrumental: Path
    vocals: Path
    singer: float  # 0..1, the player's Singer slider
    lyrics: Lyrics
    offset: float  # seconds, the player's Sync


@dataclass(frozen=True)
class Options:
    height: int
    brightness: float  # of the picture behind the lyrics, 0..1
    crf: int
    audio_kbps: int
    still_fps: int  # for pictures, and videos too slow for smooth lyrics
    title_seconds: float
    visual_width: int  # animations are drawn this wide, then enlarged
    visual_strength: float
    screens: screens.ScreenOptions


def make_video(job: Job, opts: Options, out: Path, progress: Callable[[float], None],
               started: Callable[[subprocess.Popen], None] = lambda proc: None) -> None:
    """Write the video to `out`. `started` gets the ffmpeg process, to stop it with."""
    ffmpeg = media.ffmpeg_with_subtitles()
    width = 2 * round(opts.height * 16 / 18)
    with tempfile.TemporaryDirectory(prefix="karaoke-export-") as tmp:
        work = Path(tmp)
        (work / "lyrics.ass").write_text(screens.ass(
            job.lyrics, opts.screens, job.duration, job.offset, job.title, job.artist,
            opts.title_seconds), "utf-8")
        for font in FONTS.glob("*.ttf"):
            (work / font.name).write_bytes(font.read_bytes())
        fps = opts.still_fps
        draw = None  # the program that draws an animation
        if job.video:
            source = [*(["-stream_loop", "-1"] if job.loop else []), "-i",
                      str(job.video.absolute())]
            own = media.frame_rate(job.video)
            if own and 20 <= own <= 60:
                fps = own
            picture = (f"[0:V:0]fps={fps:g},scale={width}:{opts.height}:"
                       "force_original_aspect_ratio=increase:out_range=tv:"
                       f"out_color_matrix=bt709,crop={width}:{opts.height},setsar=1,"
                       f"format=yuv420p,{_darken(opts.brightness)},"
                       "tpad=stop=-1:stop_mode=clone")  # a video shorter than its sound
        elif job.style:
            small = min(opts.visual_width, width), 2 * round(
                min(opts.visual_width, width) * opts.height / width / 2)
            draw = visuals.command(job.levels.absolute(), job.style, *small, fps, job.duration,
                                   job.singer, opts.visual_strength, opts.brightness)
            source = ["-f", "rawvideo", "-pix_fmt", "rgb24", "-video_size",
                      f"{small[0]}x{small[1]}", "-framerate", f"{fps:g}", "-i", "pipe:0"]
            picture = (f"[0:v]scale={width}:{opts.height}:flags=bicubic:out_range=tv:"
                       "out_color_matrix=bt709,setsar=1,format=yuv420p")
        else:
            background(job.picture, width, opts.height, opts.brightness, work / "back.png",
                       job.blur)
            source = ["-loop", "1", "-framerate", f"{fps:g}", "-i", "back.png"]
            picture = "[0:v]scale=out_range=tv:out_color_matrix=bt709,format=yuv420p"
        # File names are relative to the working folder: a Windows path would need escaping.
        graph = (f"{picture},ass=lyrics.ass:fontsdir=.[v];"
                 f"[2:a]volume={job.singer:.3f}[voice];[1:a][voice]amix=inputs=2:normalize=0[a]")
        args = [ffmpeg, "-v", "error", *([] if draw else ["-nostdin"]), "-y", *source,
                "-i", str(job.instrumental.absolute()), "-i", str(job.vocals.absolute()),
                "-filter_complex", graph, "-map", "[v]", "-map", "[a]",
                "-t", f"{job.duration:.3f}",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", str(opts.crf),
                "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
                "-c:a", "aac", "-b:a", f"{opts.audio_kbps}k", "-ar", "44100",
                "-map_metadata", "-1", "-map_chapters", "-1",
                "-metadata", f"title={job.title}", "-metadata", f"artist={job.artist}",
                "-movflags", "+faststart", "-progress", "pipe:1", "-nostats",
                str(out.absolute())]
        with (work / "errors.txt").open("w+b") as errors, \
                (work / "drawing.txt").open("w+b") as drawing:
            # Nobody has to stop the drawing: it ends when ffmpeg no longer reads.
            drawer = subprocess.Popen(
                _gently(draw), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=drawing,
                env=visuals.environment(), creationflags=_WINDOWS_FLAGS) if draw else None
            try:
                proc = subprocess.Popen(_gently(args), cwd=work, stdout=subprocess.PIPE,
                                        stdin=drawer.stdout if drawer else None, stderr=errors,
                                        creationflags=_WINDOWS_FLAGS, **media.TEXT)
            finally:
                if drawer:
                    drawer.stdout.close()  # ffmpeg has it
            started(proc)
            with proc:
                for line in proc.stdout:
                    key, _, value = line.strip().partition("=")
                    if key == "out_time_us" and value.lstrip("-").isdigit():
                        progress(min(1.0, max(0.0, int(value) / 1e6 / job.duration)))
            drawn = drawer.wait() if drawer else 0
            errors.seek(0)
            drawing.seek(0)
            said = errors.read().decode("utf-8", "replace").strip()
            if drawn and not proc.returncode:  # ffmpeg takes the end of the pictures as the end
                raise media.MediaError("the animation was not drawn: "
                                       + drawing.read().decode("utf-8", "replace")[-600:])
    if proc.returncode:
        raise media.MediaError(said[-600:] or f"ffmpeg exited with {proc.returncode}")


_WINDOWS_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0) | \
    getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)


def _gently(args: list[str]) -> list[str]:
    return args if os.name == "nt" else ["nice", "-n", "10", *args]


def _darken(brightness: float) -> str:
    """Mix the picture with the background colour. ffmpeg's drawbox does the same, five times
    slower than all the rest together."""
    r, g, b = BACKGROUND
    y = 0.2126 * r + 0.7152 * g + 0.0722 * b  # BT.709, to the 16-235 range of video
    back = {"y": 16 + y * 219 / 255, "u": 128 + (b - y) / 1.8556 * 224 / 255,
            "v": 128 + (r - y) / 1.5748 * 224 / 255}
    return "lutyuv=" + ":".join(f"{c}=val*{brightness:.3f}+{v * (1 - brightness):.3f}"
                                for c, v in back.items())


def background(picture: Path | None, width: int, height: int, brightness: float,
               out: Path, blur: bool) -> None:
    """What is behind the lyrics when nothing moves there: a picture, or the player's dark
    background with a glow at the bottom."""
    from PIL import Image, ImageFilter, ImageOps

    plain = Image.new("RGB", (width, height), BACKGROUND)
    if picture:
        with Image.open(picture) as im:
            cover = ImageOps.fit(im.convert("RGB"), (width, height))
        if blur:
            cover = cover.filter(ImageFilter.GaussianBlur(height / 28))
        Image.blend(plain, cover, brightness).save(out)
        return
    glow = ImageOps.invert(Image.radial_gradient("L")).resize((width * 3 // 2, height * 6 // 5))
    plain.paste(GLOW, (-width // 4, height // 2), glow.point(lambda v: max(0, v - 74) * 2 // 3))
    plain.save(out)


class Exporter:
    """Makes the videos that were asked for, one at a time, in the server."""

    def __init__(self, service):
        self.svc, self.db = service, service.db
        self._wake = threading.Condition()
        self._thread: threading.Thread | None = None
        self._stopping = False
        self._now: str | None = None  # the export being made
        self._proc: subprocess.Popen | None = None
        self._cancelled: set[str] = set()
        service.exporter = self

    def start(self) -> None:
        self._stopping = False
        self._thread = threading.Thread(target=self._run, name="export", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop with the server. The video being made starts again with it."""
        with self._wake:
            self._stopping = True
            self._kill()
            self._wake.notify_all()
        if self._thread:
            self._thread.join()

    def wake(self) -> None:
        with self._wake:
            self._wake.notify_all()

    def cancel(self, export_id: str) -> None:
        """Returns when the video is no longer being made, so its file can be removed."""
        with self._wake:
            self.db.update_export(export_id, status="cancelled")  # not to be started (again)
            if self._now == export_id:
                self._cancelled.add(export_id)
                self._kill()
                self._wake.wait_for(lambda: self._now != export_id)

    def _kill(self) -> None:
        if self._proc is not None:
            self._proc.kill()

    def _run(self) -> None:
        while True:
            with self._wake:
                self._now = None
                self._wake.notify_all()
                self._wake.wait_for(lambda: self._stopping or self.db.next_export())
                if self._stopping:
                    return
                row = self.db.next_export()
                if row is None:  # cancelled meanwhile
                    continue
                self._now = row["id"]
                self.db.update_export(self._now, status="running", progress=0.0)
            self.make(row)

    def make(self, row: dict) -> None:
        export_id, song_id = row["id"], row["song_id"]
        part = None
        shown = 0.0

        def progress(done: float) -> None:
            nonlocal shown
            if done - shown >= 0.01:
                shown = done
                self.db.update_export(export_id, progress=round(done, 3))

        def started(proc: subprocess.Popen) -> None:
            with self._wake:
                self._proc = proc
                if self._stopping or export_id in self._cancelled:
                    proc.kill()

        try:
            job, opts, out = self.svc.export_job(row)
            part = out.with_name(f".{export_id}.part.mp4")
            make_video(job, opts, part, progress, started)
            out = self.svc.free_name(out)
            part.replace(out)
            self.db.update_export(export_id, status="done", progress=1.0, path=str(out),
                                  size=out.stat().st_size)
            log.info("video exported", extra={"song_id": song_id, "export_id": export_id,
                                              "mb": round(out.stat().st_size / 1e6, 1)})
        except Exception as exc:  # whatever happened, the page must show it
            if not self._stopping and export_id not in self._cancelled:
                log.error("video export failed", exc_info=True,
                          extra={"song_id": song_id, "export_id": export_id})
                self.db.update_export(export_id, status="error", error=_reason(exc))
        finally:
            with self._wake:
                self._proc = None
                self._cancelled.discard(export_id)
            if part is not None:
                try:
                    part.unlink(missing_ok=True)
                except OSError as exc:
                    log.error("could not remove an unfinished video",
                              extra={"file": str(part), "error": str(exc)})


def _reason(exc: Exception) -> str:
    if isinstance(exc, ExportError):
        return str(exc)
    text = str(exc)
    if "No space left" in text or "not enough space" in text:
        return "The disk is full. Free some space and try again."
    if isinstance(exc, PermissionError) or "Permission denied" in text:
        return "Karaoke may not write in the folder for videos. Choose another one in Settings " \
               "→ Video export."
    return "The video could not be made. Details are in the server log."
