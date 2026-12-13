"""Tests for LAN Cast/AirPlay discovery, CastV2 protobuf framing, and Cast API routes."""

import shutil
import struct
from pathlib import Path

from fastapi.testclient import TestClient

from karaoke import cast, server


def test_cast_message_encode_decode_roundtrip():
    payload = {"type": "LOAD", "requestId": 7, "autoplay": True, "currentTime": 12.5}
    framed = cast.encode_cast_message("sender-0", "transport-1", cast.NS_MEDIA, payload)
    (size,) = struct.unpack(">I", framed[:4])
    assert size == len(framed) - 4
    decoded = cast.decode_cast_message(framed[4:])
    assert decoded == {
        "source_id": "sender-0",
        "destination_id": "transport-1",
        "namespace": cast.NS_MEDIA,
        "payload": payload,
    }


def test_parse_googlecast_and_airplay_info():
    hub = cast.parse_googlecast_info(
        "Google-Nest-Hub-abc._googlecast._tcp.local.",
        ["192.168.0.25"],
        8009,
        {b"fn": b"Kitchen Hub", b"md": b"Google Nest Hub", b"id": b"abc", b"ca": b"2053"},
    )
    assert hub is not None
    assert (hub.id, hub.name, hub.kind, hub.can_cast) == (
        "cast:abc", "Kitchen Hub", "display", True,
    )

    mini = cast.parse_googlecast_info(
        "Google-Nest-Mini-xyz._googlecast._tcp.local.",
        ["192.168.0.241"],
        8009,
        {b"fn": b"Living Room speaker", b"md": b"Google Nest Mini", b"id": b"xyz", b"ca": b"2052"},
    )
    assert mini is not None and mini.kind == "audio" and mini.can_cast

    roku = cast.parse_airplay_info(
        "Roku Express 4K._airplay._tcp.local.",
        ["192.168.0.139"],
        7000,
        {b"model": b"3941X2"},
        self_ips={"192.168.0.187"},
    )
    assert roku is not None and roku.name == "Roku Express 4K" and not roku.can_cast
    assert cast.parse_airplay_info(
        "This Mac._airplay._tcp.local.",
        ["192.168.0.187"],
        7000,
        {},
        self_ips={"192.168.0.187"},
    ) is None


def test_cast_devices_and_mixed_audio_endpoints(service, tone_mp3, tmp_path, monkeypatch):
    src = shutil.copy(tone_mp3, tmp_path / "song.mp3")
    song = service.add_file(Path(src), enqueue=False)
    d = service.song_dir(song["id"])
    d.mkdir(parents=True)
    for stem in ("instrumental.mp3", "vocals.mp3"):
        shutil.copy(tone_mp3, d / stem)

    fake = cast.CastDevice(
        id="cast:hub1", name="Living Room Hub", model="Google Nest Hub",
        kind="display", protocol="chromecast", host="192.168.0.25", port=8009, can_cast=True,
    )
    monkeypatch.setattr(cast, "discover_devices", lambda **kw: [fake])
    monkeypatch.setattr(server, "lan_addresses", lambda: ["192.168.0.187", "100.70.141.50"])

    with TestClient(server.create_app(service, start_pipeline=False)) as c:
        res = c.get("/api/cast/devices").json()
        assert len(res["devices"]) == 1 and res["devices"][0]["name"] == "Living Room Hub"
        assert res["active"] == {"active": False}

        # singer=0 streams instrumental directly; singer=0.25 mixes via ffmpeg and caches
        r0 = c.get(f"/api/cast/audio/{song['id']}?singer=0")
        assert r0.status_code == 200 and r0.headers["content-type"] == "audio/mpeg"
        r1 = c.get(f"/api/cast/audio/{song['id']}?singer=0.25")
        assert r1.status_code == 200 and (d / "cast_25.mp3").is_file()
