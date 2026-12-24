import subprocess
from pathlib import Path

import numpy as np
import pytest

from karaoke import media


@pytest.fixture
def data_dir(tmp_path, monkeypatch) -> Path:
    d = tmp_path / "data"
    monkeypatch.setenv("KARAOKE_DATA_DIR", str(d))
    return d


@pytest.fixture
def tone_mp3(tmp_path) -> Path:
    """A 2-second sine tone, encoded by the real ffmpeg (as the app would read it)."""
    path = tmp_path / "Artist - Song Title.mp3"
    t = np.linspace(0, 2, 2 * 44100, endpoint=False, dtype=np.float32)
    audio = (0.2 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    subprocess.run([media.ffmpeg_exe(), "-v", "error", "-y", "-f", "f32le", "-ar", "44100",
                    "-ac", "1", "-i", "-", str(path)], input=audio.tobytes(), check=True)
    return path


class FakePipeline:
    """Stands in for the background worker: records what would be processed."""

    def __init__(self):
        self.calls: list[tuple[str, str]] = []

    def enqueue(self, song_id: str, from_step: str = "extract") -> None:
        self.calls.append((song_id, from_step))


@pytest.fixture
def calm_weather(monkeypatch):
    """No test asks the National Weather Service."""
    from karaoke import georgia, weather_alerts

    fetch = georgia.fetch
    monkeypatch.setattr(georgia, "fetch", lambda url, settings: '{"features": []}'
                        if url == weather_alerts.URL else fetch(url, settings))


@pytest.fixture
def service(data_dir, calm_weather):
    from karaoke.config import Settings
    from karaoke.service import Service

    svc = Service(Settings())
    svc.attach_pipeline(FakePipeline())
    return svc
