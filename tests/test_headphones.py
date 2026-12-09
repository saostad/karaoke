"""The singer's headphones (karaoke/static/app.js), run with node on simulated sound outputs."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

APP_JS = Path(__file__).resolve().parent.parent / "karaoke" / "static" / "app.js"

SIM = Path(__file__).with_name("headphones_sim.js")


def node(what, data):
    exe = shutil.which("node")
    if exe is None:
        pytest.skip("node is not installed: cannot run the player's JavaScript")
    out = subprocess.run([exe, str(SIM), str(APP_JS), what, json.dumps(data)],
                         capture_output=True, text=True, encoding="utf-8")
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def simulate(**over):
    return node("simulate", {"mainSpeed": 1.0, "mainLatency": 0.02, "hpSpeed": 1.0,
                             "hpLatency": 0.02, "from": 60.0, "lead": 0.0, "seconds": 60,
                             "settle": 1} | over)


def test_late_bluetooth_headphones_are_heard_in_time_with_the_speakers():
    got = simulate(hpLatency=0.25)
    assert got["worst"] < 0.001 and got["starts"] == 1


def test_clocks_that_run_apart_are_kept_together_without_a_gap():
    # 200 ppm apart: 84 ms by the end of a 7 minute song if nothing corrected it
    got = simulate(hpSpeed=1.0002, hpLatency=0.15, seconds=420)
    assert got["worst"] < 0.01 and got["starts"] == 1


def test_timing_button_plays_the_headphones_earlier():
    assert simulate(lead=0.12)["worst"] < 0.001


def test_stopping_leaves_nothing_playing():
    got = simulate(seconds=5)
    assert (got["running"], got["left"], got["timers"]) == (1, 0, 0)


def out(device_id, label):
    return {"kind": "audiooutput", "deviceId": device_id, "label": label}


SPEAKERS, USB = out("spk", "MacBook Pro Speakers"), out("usb", "USB Audio")


def pick(system, audience="", headphones="usb", devices=(SPEAKERS, USB)):
    default = [out("default", f"Default - {system}")]
    return node("pick", {"devices": default + list(devices), "audience": audience,
                         "headphones": headphones})


def test_headphones_next_to_the_computers_own_output():
    got = pick("MacBook Pro Speakers")
    assert got["headphones"] == "usb" and got["problem"] == ""


def test_the_voice_never_goes_where_the_audience_listens():
    # macOS makes new headphones the default output, so "computer's choice" is them too
    got = pick("USB Audio")
    assert got["headphones"] is None and got["problem"] == "same"
    assert pick("USB Audio", audience="spk")["headphones"] == "usb"
    assert pick("MacBook Pro Speakers", audience="usb")["problem"] == "same"


def test_unplugged_outputs():
    got = pick("MacBook Pro Speakers", devices=(SPEAKERS,))
    assert got["headphones"] is None and got["problem"] == "missing"
    got = pick("USB Audio", audience="spk", devices=(USB,))
    assert got["audienceLost"] and got["audience"] == "" and got["problem"] == "same"
