"""Recording the singer (karaoke/static/app.js, run with node): where the voice is placed in the
song, the voice effects and the downloaded sound file."""

import base64
import json
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

from karaoke import config

APP_JS = Path(__file__).resolve().parent.parent / "karaoke" / "static" / "app.js"

SIM = Path(__file__).with_name("record_sim.js")


def run(**job):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed: cannot run the page's JavaScript")
    got = subprocess.run([node, str(SIM), str(APP_JS), json.dumps(job)],
                         capture_output=True, text=True, encoding="utf-8")
    assert got.returncode == 0, got.stderr
    return json.loads(got.stdout)


def take(*steps, seconds=30, rate=1000):
    return run(take={"seconds": seconds, "rate": rate, "steps": list(steps)})


def test_the_voice_lands_where_it_was_sung_in_the_song():
    # The song plays from context time 10 at its 5th second. What the microphone brings in at
    # 10.3 was sung 0.2 s earlier, at 10.1: the song's 5.1 s.
    got = take({"started": [10, 5]}, {"add": [9900, 100, 0.5, 0.2]}, {"add": [10300, 100, 1, 0.2]})
    assert got["runs"] == [[5100, 5200, 1]]  # the first part was sung before recording started
    assert got["spans"] == [[5.1, 5.2]] and got["first"] == 5.1 and got["last"] == 5.2


@pytest.mark.parametrize("source", ["android", "browser"])
def test_capture_stays_contiguous_when_output_latency_changes(source):
    got = run(clock=source)["clock"]
    assert got["contiguous"]
    assert len(got["spans"]) == 1
    assert got["spans"][0] == pytest.approx([0.9, 0.9 + got["length"] / 48000])
    # A new mic session uses the new latency estimate.
    first = round(got["now"] * 48000) - 4096 if source == "android" else 96000
    assert got["next"] == first - 7680
    assert got["invalid"] == pytest.approx(0.06)


def test_pausing_and_moving_in_the_song_keeps_each_part_in_its_place():
    got = take({"started": [10, 5]}, {"stopped": 11},  # the song's 5…6 s, then a pause
               {"started": [12, -8]},  # moved: its 20th second plays at context time 12
               {"add": [10900, 200, 1, 0]},  # 10.9…11.1: only until the pause
               {"add": [11500, 100, 3, 0]},  # paused: nothing
               {"add": [12000, 100, 2, 0]})
    assert got["runs"] == [[5900, 6000, 1], [20000, 20100, 2]]
    assert got["spans"] == [[5.9, 6.0], [20.0, 20.1]]


def test_a_part_sung_again_replaces_what_was_there():
    got = take({"started": [0, 0]}, {"add": [2000, 1000, 1, 0]}, {"stopped": 4},
               {"started": [10, 7.5]}, {"add": [10000, 1000, 2, 0]})  # 2.5…3.5 s again
    assert got["runs"] == [[2000, 2500, 1], [2500, 3500, 2]]
    assert got["sung"] == pytest.approx(1.5)


def test_nothing_is_written_past_the_end_of_the_song():
    got = take({"started": [0, 0]}, {"add": [1900, 300, 1, 0]}, seconds=2)
    assert got["runs"] == [[1900, 2000, 1]]


def test_the_effects_are_the_ones_settings_offer():
    assert run()["effects"] == list(config.VOICE_EFFECTS)
    field = next(f for f in config.FIELDS if f.key == "record_effect")
    assert field.choices == config.VOICE_EFFECTS and field.default in config.VOICE_EFFECTS


def test_auto_tune_is_what_settings_offer():
    assert run()["tune_modes"] == list(config.TUNE_MODES)
    field = next(f for f in config.FIELDS if f.key == "record_autotune")
    assert field.choices == config.TUNE_MODES and field.default == "off"


def test_noise_choices_are_what_settings_offer():
    assert run()["noise_modes"] == list(config.NOISE_MODES)
    field = next(f for f in config.FIELDS if f.key == "record_noise")
    assert field.choices == config.NOISE_MODES and field.default == "light"
    field = next(f for f in config.FIELDS if f.key == "record_mic_sensitivity")
    assert (field.default, field.min, field.max) == (50, 0, 100)


@pytest.mark.parametrize(("mode", "quieter", "cleaner"), [("light", 12, 2), ("strong", 18, 0)])
def test_the_rooms_noise_is_taken_out_and_the_voice_kept(mode, quieter, cleaner):
    got = run(noise={"rate": 48000, "mode": mode, "level": 0.01})["noise"]
    assert got["pauses_db"] <= -quieter  # between the lines: the room is that much quieter
    assert got["voice_snr_after"] > got["voice_snr_before"] + cleaner  # the voice: not worse
    assert got["same_length"] and got["silent_kept"]


def test_a_take_without_a_pause_keeps_the_voice():
    got = run(noise={"rate": 48000, "mode": "strong", "level": 0.01, "pauses": False})["noise"]
    assert got["notes"]["no_pause"]  # the quietest moments are the voice: nothing learned as noise
    assert got["voice_snr_after"] > got["voice_snr_before"] - 1


@pytest.mark.parametrize(("mode", "quieter"), [("light", 18), ("strong", 35)])
def test_scratches_between_the_lines_are_taken_out(mode, quieter):
    got = run(noise={"rate": 48000, "mode": mode, "level": 0.003, "scratches": True})["noise"]
    assert got["pauses_db"] <= -quieter
    assert got["loud_line_db"] > -1  # the singing itself stays


def test_mic_sensitivity_decides_whether_a_soft_line_is_kept():
    soft = {"rate": 48000, "mode": "strong", "level": 0.003, "soft": 0.03}  # the line at −30 dB
    low, high = (run(noise={**soft, "sensitivity": s})["noise"] for s in (10, 90))
    assert low["soft_line_db"] < -30 and low["loud_line_db"] > -1
    assert high["soft_line_db"] > -3


def test_the_noise_is_taken_out_before_the_notes_are_tuned():
    got = run(noise={"rate": 44100, "mode": "light", "level": 0.01, "through": "work"})["noise"]
    assert got["pauses_db"] <= -12 and got["same_length"]


SONG = [[0.5, -1200], [0.6, -1000], [0.5, -900], [0.7, -700], [0.6, -500]]  # A3 B3 C4 D4 E4
OUT_OF_TUNE = [[0.5, -1160], [0.6, -1035], [0.5, -875], [0.7, -745], [0.6, -470]]


@pytest.mark.parametrize("mode", ["natural", "strong"])
def test_auto_tune_puts_each_note_on_the_songs_note(mode):
    got = run(tune={"rate": 48000, "notes": OUT_OF_TUNE, "ref": SONG, "mode": mode})["tune"]
    assert got["before"] == [c for _, c in OUT_OF_TUNE]
    assert all(abs(a - c) <= 3 for a, (_, c) in zip(got["after"], SONG, strict=True))
    assert got["scale"] == [0, 200, 300, 500, 700] and got["same_length"]


def test_auto_tune_keeps_a_songs_quarter_tones():
    koron = [[0.6, -1200], [0.6, -1050], [0.6, -900], [0.6, -1050]]  # a Persian mode's koron
    got = run(tune={"rate": 48000, "notes": [[d, c + 30] for d, c in koron], "ref": koron,
                    "mode": "natural"})["tune"]
    assert all(abs(a - c) <= 3 for a, (_, c) in zip(got["after"], koron, strict=True))
    assert got["scale"] == [0, 150, 300]


def test_without_the_original_singer_auto_tune_uses_the_semitones():
    got = run(tune={"rate": 48000, "notes": OUT_OF_TUNE, "ref": None, "mode": "strong"})["tune"]
    assert all(abs(a - round(c / 100) * 100) <= 3
               for a, (_, c) in zip(got["after"], OUT_OF_TUNE, strict=True))


def test_natural_keeps_the_vibrato_and_strong_holds_the_note():
    note = [[1.5, -860]]
    natural, strong = (run(tune={"rate": 48000, "notes": note, "ref": [[1.5, -900]],
                                 "mode": m, "vibrato": 50})["tune"] for m in ("natural", "strong"))
    assert natural["swing_after"] > natural["swing_before"] * 0.8
    assert strong["swing_after"] < strong["swing_before"] * 0.25


WRONG = [[0.5, -1200 + 380], [0.6, -1000 - 420], [0.5, -900 + 330], [0.7, -700 - 500],
         [0.6, -500 + 300]]  # SONG sung 3 to 5 semitones off


def test_follow_the_melody_puts_even_a_wrong_note_on_the_singers_note():
    got = run(tune={"rate": 48000, "notes": WRONG, "ref": SONG, "mode": "follow"})["tune"]
    assert all(abs(a - c) <= 5 for a, (_, c) in zip(got["after"], SONG, strict=True)), got
    natural = run(tune={"rate": 48000, "notes": WRONG, "ref": SONG, "mode": "natural"})["tune"]
    assert sum(abs(a - c) > 50 for a, (_, c) in zip(natural["after"], SONG, strict=True)) >= 3


def test_follow_keeps_the_singers_own_octave():
    low = [[d, c - 1200 + 60] for d, c in SONG]  # an octave below the original, a little off
    got = run(tune={"rate": 48000, "notes": low, "ref": SONG, "mode": "follow"})["tune"]
    assert all(abs(a - (c - 1200)) <= 5 for a, (_, c) in zip(got["after"], SONG, strict=True))


def test_a_harmony_sings_a_third_above():
    got = run(tune={"rate": 48000, "notes": OUT_OF_TUNE, "ref": SONG, "mode": "follow",
                    "harmony": True})["tune"]
    gaps = [h - a for h, a in zip(got["harmony"], got["after"], strict=True)]
    assert all(290 <= g <= 410 for g in gaps), gaps


@pytest.mark.parametrize("lines", [True, False])  # the lyrics' lines, or the pauses
def test_each_line_is_moved_to_start_with_the_original_singer(lines):
    got = run(timing={"rate": 48000, "late": [180, -150, 0, 300], "lines": lines})["timing"]
    assert len(got["starts"]) == 4 and got["same_length"]
    assert all(abs(a - b) <= 25 for a, b in zip(got["starts"], got["theirs"], strict=True)), got
    assert got["notes"]["moved"] == 3


def test_help_me_sing_is_a_setting():
    field = next(f for f in config.FIELDS if f.key == "record_help")
    assert field.kind == "bool" and field.default is False


def paths(got, a, b, seen=()):
    """Every route through the graph from node a to node b (cycles taken once)."""
    if a == b:
        return [[b]]
    return [[a, *p] for n in got["graph"][a]["to"] if n not in seen
            for p in paths(got, n, b, (*seen, a))]


def test_no_effects_leaves_the_voice_as_it_is():
    got = run(chain={"name": "none", "amount": 1, "level": 3})
    assert paths(got, got["input"], got["output"]) == [[got["input"], got["output"]]]
    assert got["graph"][got["input"]]["gain"] == 0  # untouched (no auto-level boost on raw)


def test_the_studio_voice_is_cleaned_up_and_sounds_in_a_room():
    got = run(chain={"name": "studio", "amount": 1, "level": 2})
    assert got["graph"][got["input"]]["gain"] == 2  # auto-leveling gain applied before chain
    kinds = {n["kind"] for n in got["graph"]}
    assert {"filter", "compressor", "shaper", "delay", "lfo", "merger", "room"} <= kinds
    assert sum(1 for n in got["graph"] if n["kind"] == "compressor") == 2  # dual-stage studio comp
    assert got["lfosStopped"] is True  # dispose() stops doubler LFO cleanly
    room = next(n for n in got["graph"] if n["kind"] == "room")["room"]
    # 1.5 s IR with clean pre-delay (sample 0 is 0), early energy, and damped decay tail
    assert room[0] == 1500 and room[1] == 0 and room[3] < room[2] / 200
    wet = [i for i, n in enumerate(got["graph"]) if n["kind"] == "gain" and n["gain"] == 0.22]
    assert next(n for n in got["graph"] if n["kind"] == "room")["to"] == wet


def reach(got, a):
    seen, todo = set(), [a]
    while todo:
        for m in got["graph"][todo.pop()]["to"]:
            if m not in seen:
                seen.add(m)
                todo.append(m)
    return seen


def test_the_echo_repeats_and_amount_zero_leaves_out_room_and_echo():
    got = run(chain={"name": "echo", "amount": 2})
    delays = [i for i, n in enumerate(got["graph"]) if n["kind"] == "delay" and n["delay"] >= 0.3]
    assert sorted(got["graph"][d]["delay"] for d in delays) == [0.34, 0.51]  # stereo ping-pong
    for d in delays:
        assert d in reach(got, d) and got["output"] in reach(got, d)  # comes round again
    wet = [round(n["gain"], 2) for n in got["graph"]
           if n["kind"] == "gain" and round(n["gain"], 2) in (0.48, 0.64)]
    assert sorted(wet) == [0.48, 0.64]  # room and echo shares, twice as much
    dry = run(chain={"name": "echo", "amount": 0})
    assert {n["kind"] for n in dry["graph"]} == {"gain", "filter", "compressor", "shaper"}


def test_every_voice_pack_builds_a_valid_chain():
    for name in config.VOICE_EFFECTS:
        got = run(chain={"name": name, "amount": 1})
        assert got["output"] in reach(got, got["input"])
        assert got["lfosStopped"] is True


def test_voice_take_auto_levels_quiet_and_loud_takes():
    quiet = take({"started": [0, 0]}, {"add": [0, 1000, 0.035, 0]}, seconds=2)
    assert quiet["levelGain"] == pytest.approx(4.0)
    loud = take({"started": [0, 0]}, {"add": [0, 1000, 0.4, 0]}, seconds=2)
    assert loud["levelGain"] * 0.4 == pytest.approx(0.14)
    very_quiet = take({"started": [0, 0]}, {"add": [0, 1000, 0.01, 0]}, seconds=2)
    assert very_quiet["levelGain"] == 12  # no unbounded boost
    intro = take({"started": [0, 0]}, {"add": [0, 5000, 0.008, 0]}, {"add": [5000, 1000, 0.2, 0]})
    assert intro["levelGain"] == pytest.approx(0.7)  # the line sets the level
    silent = take({"started": [0, 0]}, {"add": [0, 1000, 0.001, 0]}, seconds=2)
    assert silent["levelGain"] == 1.0  # never boosts room noise floor


@pytest.mark.parametrize("rate", [44100, 48000])
def test_de_esser_only_softens_harsh_consonants_and_preserves_raw(rate):
    got = run(dynamics=rate)["dynamics"]
    assert got["untouched"] and 0.95 < got["level"] < 1.05
    assert 0.55 < got["sibilant"] < 0.7
    assert got["vowel"] == 1 and got["recovered"] > 0.99


def test_mix_leaves_room_for_the_singer_and_rounds_only_peaks():
    got = run(dynamics=48000)["dynamics"]
    assert got["backing"] == pytest.approx([1, 1.35, 0.55])
    peaks = got["peaks"]
    assert peaks[2:5] == [-0.5, 0, 0.5]
    assert peaks == [-v for v in reversed(peaks)]
    assert 0.85 < peaks[5] < peaks[6] < 0.95


@pytest.mark.parametrize(("rate", "delay"), [(44100, -1450), (48000, 2390)])
def test_reduce_speaker_music_with_delay_singing_and_a_reflection(rate, delay):
    got = run(speakers=dict(rate=rate, delay=delay, enabled=True, leak=0.4))["speakers"]
    assert got["matches"] > 0 and got["synced"]
    assert min(got["reduction"]) > 8  # less error against the known clean voice, in dB
    assert got["outside"]  # leave the unrecorded intro and headphone retake alone


def test_speaker_cleanup_aligns_a_voice_amid_multiple_room_reflections():
    got = run(speakers=dict(rate=48000, delay=3200, enabled=True, leak=0.4, room=True))["speakers"]
    assert got["synced"] and got["outside"]
    assert min(got["reduction"]) > 10


@pytest.mark.parametrize(("jump", "leak"), [(True, 0.4), (False, 0.05)])
def test_unstable_delay_or_weak_suppression_keeps_the_original_without_a_mix(jump, leak):
    room = dict(rate=48000, delay=1300, enabled=True, leak=leak, jump=jump, room=True)
    got = run(speakers=room)["speakers"]
    assert got["unchanged"] and not got["synced"]


@pytest.mark.parametrize(("enabled", "leak"), [(False, 0.4), (True, 0)])
def test_disabled_speaker_cleanup_or_no_matching_music_preserves_the_mic(enabled, leak):
    got = run(speakers=dict(rate=48000, delay=1000, enabled=enabled, leak=leak))["speakers"]
    assert got["unchanged"]
    assert not got.get("matches")


def test_speaker_cleanup_reports_nearly_silent_backing_without_touching_the_voice():
    got = run(speakers=dict(rate=48000, delay=0, enabled=True, leak=0, quiet=True))["speakers"]
    assert got["quiet"] and got["unchanged"] and not got["matches"]


def test_live_gain_ramps_only_new_audio_and_survives_auto_leveling_and_retakes():
    steps = [{"started": [0, 0]}, {"add": [0, 200, 0.05, 0]},
             {"add": [200, 4, 0.05, 0], "db": 20}, {"add": [204, 796, 0.05, 0]}]
    boosted = take(*steps)
    runs = boosted["runs"]
    assert runs[0] == pytest.approx([0, 200, 0.05])
    peak = 0.05 * 10 ** (12 / 20)
    assert runs[-1] == pytest.approx([209, 1000, peak])
    assert [r[2] for r in runs] == pytest.approx([0.05 + (peak - 0.05) * i / 10 for i in range(11)])
    assert boosted["levelGain"] == pytest.approx(0.14 / 0.05)
    replaced = take(*steps, {"stopped": 1}, {"started": [2, 1.8]},
                    {"add": [2000, 800, 0.05, 0], "db": 0})
    assert replaced["runs"][-1] == pytest.approx([209, 1000, 0.05])
    assert replaced["levelGain"] == pytest.approx(0.14 / 0.05)


def test_meter_reflects_live_gain_and_warns_about_both_input_and_output_overload():
    levels = run(meter=[[0, [0.1] * 10, 6], [100, [0.6] * 10], [200, None],
                        [300, [0] * 10, -20], [400, [1]]])["meter"]
    assert [s["aria-valuenow"] for s in levels] == [-14, 0, -54, -54, -12]
    assert [s["hot"] for s in levels] == [False, True, False, False, True]


def test_microphone_meter_shows_peaks_decays_holds_overload_and_resets():
    levels = run(meter=[[0, [0]], [100, [0, -0.1]], [200, [0, 1]], [300, [0]],
                        [1100, [0]], [1200, [-1]], [1300, None]])["meter"]
    assert [s["aria-valuenow"] for s in levels] == [-54, -20, 0, -5, -43, 0, -54]
    assert [s["hot"] for s in levels] == [False, False, True, True, False, True, False]
    assert levels[2]["--mic-empty"] == 0 and levels[-1]["--mic-empty"] == 100


def test_the_download_is_a_wav_file_any_player_reads():
    got = run(wav={"rate": 8000, "channels": [[0.5, -1, 2], [0, -0.25, -3]]})
    data = base64.b64decode(got["wav"])
    riff, size, wave, fmt, fmt_size, pcm, ch, rate, per_second, block, bits, tag, n = struct.unpack(
        "<4sI4s4sIHHIIHH4sI", data[:44])
    assert (riff, wave, fmt, tag) == (b"RIFF", b"WAVE", b"fmt ", b"data")
    assert (size, fmt_size, pcm, ch, rate, per_second, block, bits, n) == (
        36 + 12, 16, 1, 2, 8000, 32000, 4, 16, 12)
    # left, right in turn; out-of-range sound is held at the loudest a file can be
    assert struct.unpack("<6h", data[44:]) == (16384, 0, -32768, -8192, 32767, -32768)


@pytest.mark.parametrize("key", [0, 2])
def test_unverified_speaker_recording_ignores_saved_song_mix_and_timing_for_preview_and_export(key):
    got = run(preview={
        "seconds": 180,
        "key": key,
        "spans": [[17, 25, 0], [25, 29, 0.6]],
        "opts": {"music": True, "singer": 0.8, "shift": 0.25},
        "steps": [{"play": True}, {"mix": {"music": True, "singer": 1}}, {"seek": 5}],
        "export": True,
    })
    for event in got["preview"]:
        assert event["gainI"] == event["gainV"] == 0
        assert [s["buf"] for s in event["active"]] == ["voice"]
    assert got["preview"][0]["active"][0]["offset"] == 17
    assert got["preview"][2]["active"][0]["offset"] == 22
    assert got["render"] == {"length": 1200, "sources": [{"buf": "voice", "offset": 17}]}


def test_cleaned_speaker_recording_mixes_once_at_the_recorded_offset():
    got = run(preview={
        "seconds": 90, "spans": [[17, 29, 0]],
        "opts": {"speakerSynced": True, "music": True, "singer": 0, "shift": 0},
        "steps": [{"play": True}, {"mix": {"music": False}}], "export": True,
    })
    first, second = got["preview"]
    assert first["gainI"] == 1 and first["gainV"] == 0
    assert second["gainI"] == second["gainV"] == 0
    assert got["render"] == {"length": 1200, "sources": [
        {"buf": "instrumental", "offset": 17}, {"buf": "voice", "offset": 17},
    ]}


def test_only_a_complete_headphone_retake_restores_the_mix_options():
    def preview(end):
        return run(preview={
            "seconds": 30, "spans": [[0, 10.01, 0], [0, end]],
            "opts": {"music": True}, "steps": [{"play": True}],
        })["preview"][0]
    assert preview(5)["gainI"] == 0
    assert preview(10)["gainI"] == 0  # even a fraction of a cleanup window remains
    assert preview(10.01)["gainI"] == 1


def test_preview_plays_only_what_was_sung_and_switches_mix_live():
    got = run(preview={
        "seconds": 40,
        "spans": [[10, 22]],
        "opts": {"music": True, "singer": 0.25},
        "steps": [
            {"now": 1.0, "play": True},
            {"now": 5.03, "mix": {"music": False}},  # switch to voice-only mid-playback
            {"now": 6.03, "pause": True},
            {"now": 8.0, "play": True},  # resumes at 5 s into the recording (song time 15 s)
            {"finish": True},
        ],
    })["preview"]
    assert got[0]["playing"] is True and got[0]["duration"] == 12
    assert got[0]["gainI"] == 1 and got[0]["gainV"] == 0.25
    assert got[0]["active"] == [
        {"buf": "instrumental", "when": 1.03, "offset": 10, "duration": 12},
        {"buf": "vocals", "when": 1.03, "offset": 10, "duration": 12},
        {"buf": "voice", "when": 1.03, "offset": 10, "duration": 12},
    ]
    # Live switch to "My voice only" mutes instrumental and vocals without stopping playback
    assert got[1]["playing"] is True and got[1]["gainI"] == 0 and got[1]["gainV"] == 0
    assert got[2]["playing"] is False and got[2]["time"] == 5 and got[2]["active"] == []
    # Resuming continues from song time 15 s for the remaining 7 s
    assert got[3]["playing"] is True
    assert got[3]["active"] == [
        {"buf": "instrumental", "when": 8.03, "offset": 15, "duration": 7},
        {"buf": "vocals", "when": 8.03, "offset": 15, "duration": 7},
        {"buf": "voice", "when": 8.03, "offset": 15, "duration": 7},
    ]
    # Reaching the end resets to 0 and fires onended
    assert got[4]["playing"] is False and got[4]["time"] == 0 and got[4]["endedCount"] == 1


def test_preview_seek_and_timing_shift_adjust_voice_offset():
    got = run(preview={
        "seconds": 30,
        "spans": [[0, 10]],
        "opts": {"music": True, "singer": 0, "shift": 0.2},
        "steps": [
            {"now": 0, "play": True},       # shift=+0.2 -> voice starts 0.2 s later at 0
            {"now": 2.03, "shift": -0.15},  # shift=-0.15 -> voice starts immediately at 2.15
            {"now": 3.03, "seek": 6.0},     # jump to 6 s -> remaining 4 s
            {"now": 3.03, "seek": 10.0},    # dragging to the end pauses instead of looping
        ],
    })["preview"]
    voice0 = next(s for s in got[0]["active"] if s["buf"] == "voice")
    assert voice0 == {"buf": "voice", "when": 0.23, "offset": 0, "duration": 9.8}
    voice1 = next(s for s in got[1]["active"] if s["buf"] == "voice")
    assert voice1 == {"buf": "voice", "when": 2.06, "offset": 2.15, "duration": 8}
    voice2 = next(s for s in got[2]["active"] if s["buf"] == "voice")
    assert voice2 == {"buf": "voice", "when": 3.06, "offset": 6.15, "duration": 4}
    assert got[3]["playing"] is False and got[3]["time"] == 10


def test_native_android_pcm16_decode_and_chunked_base64():
    raw = struct.pack("<5h", 0, 16384, 32767, -16384, -32768)
    decoded = run(pcm16=base64.b64encode(raw).decode("ascii"))["pcm16"]
    assert decoded == pytest.approx([0.0, 0.5, 32767 / 32768, -0.5, -1.0])
    # > 32 KB chunk to exercise the subarray slicing in bytesToBase64
    encoded = run(b64len=40000)["b64bytes"]
    assert base64.b64decode(encoded) == bytes(i & 0xFF for i in range(40000))
