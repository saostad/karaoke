"""Get songs from YouTube (or any other site yt-dlp supports) by link.

`lookup` reads a link's metadata quickly so the song can be listed right away; the pipeline's
download step then calls `download` to fetch the media (and uploaded lyrics subtitles).
"""

from __future__ import annotations

import logging
import re
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .language import LANGUAGES

log = logging.getLogger(__name__)

_URL = re.compile(r"https?://\S+", re.I)
_ANSI = re.compile(r"\x1b\[[0-9;]*m")


class LinkError(Exception):
    """A user-facing problem with a link (bad link, private video, too long...)."""


@dataclass
class LinkInfo:
    url: str  # canonical page URL; the library's duplicate key
    title: str
    artist: str | None
    duration: float | None


@dataclass
class Lookup:
    items: list[LinkInfo]
    rejected: list[dict[str, str]] = field(default_factory=list)  # {"url", "error"}
    playlist_title: str | None = None
    warnings: list[str] = field(default_factory=list)


@dataclass
class Downloaded:
    media: Path
    info: LinkInfo
    subtitles: dict[str, Path]  # language: .lrc made from uploaded subtitles
    warnings: list[str]
    description: str = ""  # the video's; some artists put the lyrics there


def find_url(text: str) -> str | None:
    """First http(s) link in text (a phone's share sheet sends 'Title https://...')."""
    m = _URL.search(text or "")
    return m.group(0).rstrip(".,)") if m else None


class _Logger:
    """Routes yt-dlp output to our log and keeps its warnings to show the user."""

    def __init__(self) -> None:
        self.warnings: list[str] = []

    def debug(self, msg: str) -> None:
        pass  # progress chatter; failures arrive through warning/error and exceptions

    info = debug

    def warning(self, msg: str) -> None:
        msg = _clean(msg)
        log.warning("yt-dlp warning", extra={"warning": msg})
        if msg not in self.warnings:
            self.warnings.append(msg)

    def error(self, msg: str) -> None:
        # yt-dlp raises DownloadError right after this; the caller logs and reports it.
        pass


def _clean(msg: str) -> str:
    msg = _ANSI.sub("", str(msg)).strip()
    msg = re.sub(r"^(ERROR|WARNING):\s*", "", msg)
    return re.sub(r"^\[[\w:]+\]\s*(?:[\w-]+:\s*)?", "", msg)  # "[youtube] <id>: "


def _bundled_deno() -> str | None:
    """yt-dlp needs a JavaScript runtime for YouTube; the `deno` extra installs one next to
    Python. Point yt-dlp at it so it works even when the venv's bin is not on PATH."""
    return shutil.which("deno", path=str(Path(sys.executable).parent)) or shutil.which("deno")


def _base_opts(settings, logger: _Logger) -> dict[str, Any]:
    from .media import MediaError, ffmpeg_dir

    opts: dict[str, Any] = {"quiet": True, "noprogress": True, "logger": logger,
                            "noplaylist": True}
    try:  # yt-dlp merges video + audio with ffmpeg; use the same one as the rest of the app
        opts["ffmpeg_location"] = ffmpeg_dir()
    except MediaError as exc:
        raise LinkError(str(exc)) from exc
    deno = _bundled_deno()
    if deno:
        opts["js_runtimes"] = {"deno": {"path": deno}}
    browser = settings["youtube_cookies_browser"]
    if browser != "none":
        opts["cookiesfrombrowser"] = (browser,)
    return opts


def _artist(info: dict[str, Any]) -> str | None:
    if info.get("artist"):
        return str(info["artist"]).split(",")[0].strip()
    who = info.get("channel") or info.get("uploader")
    return re.sub(r"\s*-\s*Topic$", "", who).strip() if who else None


def _link_info(info: dict[str, Any]) -> LinkInfo:
    url = info.get("webpage_url") or info.get("url") or ""
    title = (info.get("track") or info.get("title") or url).strip()
    artist = _artist(info)
    if not info.get("track") and " - " in title:  # "Artist - Title / Persian title"
        a, t = title.split(" - ", 1)
        if not info.get("artist") or a.strip().lower() == artist.lower():
            # Beats the channel name, which is often a record label.
            artist, title = a.strip(), t.strip()
    dur = info.get("duration")
    return LinkInfo(url=url, title=title, artist=artist, duration=float(dur) if dur else None)


def _run(fn, what: str):
    from yt_dlp.utils import DownloadError, ExtractorError

    try:
        return fn()
    except (DownloadError, ExtractorError) as exc:
        raise LinkError(f"{what}: {_clean(str(exc))}") from exc


def lookup(url: str, settings) -> Lookup:
    """Read a video or playlist link's metadata without downloading."""
    import yt_dlp

    link = find_url(url)
    if not link:
        raise LinkError("That is not a link. Paste a YouTube address starting with https://")
    logger = _Logger()
    opts = _base_opts(settings, logger) | {
        "skip_download": True, "extract_flat": "in_playlist",
        "playlistend": settings["youtube_playlist_limit"]}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = _run(lambda: ydl.extract_info(link, download=False), "Could not open the link")
    if not info:
        raise LinkError("Nothing to download at that link")
    max_s = settings["youtube_max_minutes"] * 60
    entries = info.get("entries") if info.get("_type") == "playlist" else [info]
    out = Lookup(items=[], playlist_title=info.get("title") if info.get("entries") else None,
                 warnings=logger.warnings)
    for entry in list(entries or [])[: settings["youtube_playlist_limit"]]:
        if not entry:
            continue
        item = _link_info(entry)
        if entry.get("is_live") or entry.get("live_status") in ("is_live", "is_upcoming"):
            out.rejected.append({"url": item.url, "error": f"{item.title}: live streams "
                                 "cannot be made into karaoke"})
        elif item.duration and item.duration > max_s:
            out.rejected.append({"url": item.url, "error": (
                f"{item.title}: {item.duration / 60:.0f} min is longer than the "
                f"{settings['youtube_max_minutes']:g} min limit (Settings → YouTube links)")})
        elif not item.url.startswith("http"):
            out.rejected.append({"url": item.url, "error": f"{item.title}: no link found"})
        else:
            out.items.append(item)
    if not out.items and not out.rejected:
        raise LinkError("That playlist has no videos")
    return out


def search(words: str, limit: int, settings) -> list[LinkInfo]:
    """The videos YouTube finds for these words."""
    import yt_dlp

    opts = _base_opts(settings, _Logger()) | {"skip_download": True, "extract_flat": True}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = _run(lambda: ydl.extract_info(f"ytsearch{limit}:{words}", download=False),
                    "YouTube search failed")
    return [_link_info(e) for e in (info or {}).get("entries") or [] if e]


def download(url: str, dest_dir: Path, settings) -> Downloaded:
    """Download one video's media (and uploaded lyrics subtitles) into dest_dir."""
    import yt_dlp

    dest_dir.mkdir(parents=True, exist_ok=True)
    logger = _Logger()
    h = settings["youtube_max_height"]
    if settings["youtube_media"] == "audio":
        fmt = "bestaudio/best"
    else:  # mp4 + m4a merges without re-encoding and plays in every browser
        fmt = (f"bv*[height<={h}][ext=mp4]+ba[ext=m4a]/bv*[height<={h}]+ba/"
               f"b[height<={h}]/b")
    opts = _base_opts(settings, logger) | {
        "format": fmt, "merge_output_format": "mp4",
        # The sharpest allowed; of those, H.264 (see media.plays_everywhere).
        "format_sort": [f"res:{h}", "vcodec:h264"],
        "outtmpl": str(dest_dir / "%(id)s.%(ext)s"),
        "writesubtitles": bool(settings["youtube_use_subtitles"]),
        "writeautomaticsub": False,  # auto captions of singing are not lyrics
        "subtitleslangs": [x for code in LANGUAGES for x in (code, f"{code}-.*")],
        "subtitlesformat": "vtt/best",
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = _run(lambda: ydl.extract_info(url, download=True), "Download failed")
    if not info:
        raise LinkError("Download failed: nothing was downloaded")
    reqs = info.get("requested_downloads") or []
    media = Path(reqs[0]["filepath"]) if reqs and reqs[0].get("filepath") else None
    if media is None or not media.is_file():
        raise LinkError("Download failed: the downloaded file is missing")
    subtitles: dict[str, Path] = {}
    for code in LANGUAGES:  # of an earlier download
        subtitles_file(media, code).unlink(missing_ok=True)
    for sub_lang, sub in (info.get("requested_subtitles") or {}).items():
        path, code = Path(sub.get("filepath") or ""), sub_lang.split("-")[0]
        if not path.is_file():
            continue
        if sub.get("ext") != "vtt":
            logger.warning(f"subtitles in {sub.get('ext')} format are not supported; "
                           "transcribing instead")
            continue
        lrc = vtt_to_lrc(path.read_text("utf-8", errors="replace"))
        if lrc.strip() and code not in subtitles:
            subtitles[code] = subtitles_file(media, code)
            subtitles[code].write_text(lrc, "utf-8")
        path.unlink(missing_ok=True)
    return Downloaded(media=media, info=_link_info(info), subtitles=subtitles,
                      warnings=logger.warnings, description=str(info.get("description") or ""))


def subtitles_file(media: Path, language: str) -> Path:
    """Where `download` puts a video's own subtitles in a language, as .lrc lyrics."""
    return media.with_suffix(f".{language}.lrc")


_CUE = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{3})\s*-->")


def vtt_to_lrc(vtt: str) -> str:
    """WebVTT subtitles → .lrc lines. Drops styling tags and [Music]-style cue labels."""
    out: list[str] = []
    last = None
    blocks = re.split(r"\n\s*\n", vtt.replace("\r\n", "\n"))
    for block in blocks:
        lines = block.strip().split("\n")
        idx = next((i for i, ln in enumerate(lines) if "-->" in ln), None)
        if idx is None:
            continue
        m = _CUE.search(lines[idx])
        if not m:
            continue
        hh, mm, ss, ms = (int(g or 0) for g in m.groups())
        start = hh * 3600 + mm * 60 + ss + ms / 1000
        text = " ".join(lines[idx + 1:])
        text = re.sub(r"<[^>]+>", "", text)
        text = re.sub(r"[\[(][^\])]*[\])]", "", text)  # [موسیقی], (Music)
        text = re.sub(r"[♪♫]", "", text)
        text = re.sub(r"\s+", " ", text).strip()
        if not text or text == last:
            continue
        last = text
        out.append(f"[{int(start // 60):02d}:{start % 60:05.2f}]{text}")
    return "\n".join(out) + ("\n" if out else "")
