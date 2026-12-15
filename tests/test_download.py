"""A recording's download: AAC frames in an .m4a (mp4Audio in app.js), as players read it."""

import base64
import json
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")


def make(frames, rate=48000, channels=2):
    job = json.dumps({"frames": frames, "rate": rate, "channels": channels})
    out = subprocess.run(
        ["node", str(ROOT / "tests" / "m4a_sim.js"), str(ROOT / "karaoke/static/app.js"), job],
        capture_output=True, text=True, check=True,
    )
    return base64.b64decode(out.stdout)


def boxes(data, start=0, end=None):
    """{path: (offset of its body, its body)} for every box; containers looked into."""
    found, end = {}, len(data) if end is None else end
    containers = {"moov", "trak", "mdia", "minf", "dinf", "stbl"}
    at = start
    while at < end:
        size, kind = struct.unpack(">I4s", data[at:at + 8])
        kind = kind.decode()
        assert size >= 8 and at + size <= end, f"{kind} does not fit"
        found[kind] = (at + 8, data[at + 8:at + size])
        if kind in containers:
            found.update({f"{kind}/{k}": v for k, v in boxes(data, at + 8, at + size).items()})
        at += size
    return found


def find(found, name):
    return next(v for k, v in found.items() if k.split("/")[-1] == name)


def test_m4a_boxes_hold_the_frames():
    sizes = [300 + (i * 37) % 200 for i in range(500)]
    data = make(sizes)
    found = boxes(data)
    assert list(found)[:2] == ["ftyp", "moov"] and "mdat" in found
    assert found["ftyp"][1][:4] == b"M4A "
    # Every frame's size, one chunk where the frames really are.
    stsz = find(found, "stsz")[1]
    assert struct.unpack(">III", stsz[:12]) == (0, 0, len(sizes))
    assert list(struct.unpack(f">{len(sizes)}I", stsz[12:])) == sizes
    stco = find(found, "stco")[1]
    mdat_at, mdat = found["mdat"]
    assert struct.unpack(">II", stco[4:12]) == (1, mdat_at) and len(mdat) == sum(sizes)
    assert mdat[:sizes[0]] == bytes([0]) * sizes[0] and mdat[sizes[0]] == 1
    # 1024 samples a frame, the length in samples of the song's rate.
    assert struct.unpack(">III", find(found, "stts")[1][4:16]) == (1, len(sizes), 1024)
    mdhd = find(found, "mdhd")[1]
    assert struct.unpack(">II", mdhd[12:20]) == (48000, 1024 * len(sizes))
    # A sound track of AAC-LC, 48 kHz, stereo.
    assert find(found, "hdlr")[1][8:12] == b"soun"
    stsd = find(found, "stsd")[1]
    assert stsd[12:16] == b"mp4a"
    assert struct.unpack(">H", stsd[8 + 8 + 8 + 8:8 + 8 + 8 + 10])[0] == 2
    esds = stsd[stsd.index(b"esds") + 8:]
    asc = esds[esds.index(b"\x05\x02") + 2:][:2]
    assert asc == bytes([(2 << 3) | (3 >> 1), ((3 & 1) << 7) | (2 << 3)])


def test_m4a_other_rates_and_mono():
    found = boxes(make([200] * 10, rate=44100, channels=1))
    esds = find(found, "stsd")[1]
    asc = esds[esds.index(b"\x05\x02") + 2:][:2]
    assert asc == bytes([(2 << 3) | (4 >> 1), ((4 & 1) << 7) | (1 << 3)])  # 44.1 kHz is 4
    assert struct.unpack(">I", find(found, "mdhd")[1][12:16])[0] == 44100
