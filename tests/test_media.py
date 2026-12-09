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


def test_only_h264_in_mp4_plays_on_every_tv(tmp_path):
    clip = ["-f", "lavfi", "-i", "testsrc=size=64x48:rate=10:duration=1", "-c:v"]
    h264 = _make(tmp_path / "h264.mp4", *clip, "libx264", "-pix_fmt", "yuv420p")
    ten_bit = _make(tmp_path / "ten.mp4", *clip, "libx264", "-pix_fmt", "yuv420p10le")
    vp9 = _make(tmp_path / "vp9.webm", *clip, "libvpx-vp9", "-pix_fmt", "yuv420p")
    assert media.plays_everywhere(h264)
    assert not media.plays_everywhere(ten_bit) and not media.plays_everywhere(vp9)


def test_video_copy_plays_everywhere_and_is_not_larger_than_asked(tmp_path):
    src = _make(tmp_path / "src.webm", "-f", "lavfi", "-i",
                "testsrc=size=200x151:rate=10:duration=1",
                "-c:v", "libvpx-vp9", "-pix_fmt", "yuv444p")
    for limit, height in ((101, 100), (1080, 150)):  # H.264 needs even sizes
        out = tmp_path / f"video{limit}.mp4"
        media.video_copy(src, out, limit, 30)
        assert media.plays_everywhere(out)
        assert f"x{height}" in media._inspect(out)[1]
    assert {p.name for p in tmp_path.iterdir()} == {"src.webm", "video101.mp4", "video1080.mp4"}
