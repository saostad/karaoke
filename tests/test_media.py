"""ffmpeg layer (karaoke/media.py): probing with ffmpeg alone, and the app's own ffmpeg."""

import subprocess
from pathlib import Path

import pytest

from karaoke import media


@pytest.fixture(autouse=True)
def fresh_ffmpeg(monkeypatch):
    monkeypatch.setattr(media, "_ffmpeg", None)  # found again in each test


def _make(path: Path, *args: str) -> Path:
    subprocess.run([media.ffmpeg_exe(), "-v", "error", "-y", *args, str(path)], check=True)
    return path


def test_probe_reads_persian_tags_and_duration(tmp_path):
    song = _make(tmp_path / "song.mp3", "-f", "lavfi", "-i", "sine=frequency=440:duration=2.5",
                 "-metadata", "title=دو پنجره", "-metadata", "artist=گوگوش")
    p = media.probe(song)
    assert (p.title, p.artist, p.has_video) == ("دو پنجره", "گوگوش", False)
    assert p.duration == pytest.approx(2.5, abs=0.1)


def test_cover_art_is_a_picture_but_not_a_video(tmp_path):
    art = _make(tmp_path / "art.png", "-f", "lavfi", "-i", "color=red:size=64x64",
                "-frames:v", "1")
    song = _make(tmp_path / "with_art.mp3", "-f", "lavfi", "-i", "sine=duration=1",
                 "-i", str(art), "-map", "0:a", "-map", "1:v", "-c:v", "png",
                 "-disposition:v", "attached_pic")
    assert media.probe(song).has_video is False
    assert media.has_picture(song) is True
    clip = _make(tmp_path / "clip.mp4", "-f", "lavfi", "-i", "testsrc=size=64x64:duration=1",
                 "-f", "lavfi", "-i", "sine=duration=1", "-shortest", "-pix_fmt", "yuv420p")
    assert media.probe(clip).has_video is True


def test_unreadable_and_silent_files_are_rejected(tmp_path):
    junk = tmp_path / "junk.mp3"
    junk.write_bytes(b"not audio")
    with pytest.raises(media.MediaError, match="Not a readable"):
        media.probe(junk)
    silent = _make(tmp_path / "video_only.mp4", "-f", "lavfi",
                   "-i", "testsrc=size=64x64:duration=1", "-pix_fmt", "yuv420p")
    with pytest.raises(media.MediaError, match="No audio"):
        media.probe(silent)


def test_without_ffmpeg_installed_the_apps_own_copy_is_used(data_dir, monkeypatch):
    monkeypatch.setattr(media.shutil, "which", lambda name: None)  # no ffmpeg on PATH
    exe = Path(media.ffmpeg_exe())
    assert exe.parent == data_dir / "runtime" / "bin"
    assert exe.name in ("ffmpeg", "ffmpeg.exe")  # the name yt-dlp looks for
    out = subprocess.run([str(exe), "-hide_banner", "-version"], capture_output=True, text=True)
    assert out.returncode == 0 and out.stdout.startswith("ffmpeg version")


def test_ffmetadata_escapes():
    text = ";FFMETADATA1\ntitle=a\\=b\;c\\\\\nartist=line1\\\nline2\n[STREAM]\ntitle=x\n"
    assert media._ffmetadata(text) == {"title": "a=b;c\\", "artist": "line1\nline2"}
