"""Radio: the presenter's sentences (karaoke/radio.py), and when they are said (static/radio.js)."""

import io
import json
import os
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from karaoke import radio, server, web
from karaoke.config import FIELDS

STATIC = Path(__file__).resolve().parent.parent / "karaoke" / "static"


def add(service, sid, title, artist, language="fa"):
    service.db.add_song(sid, title, artist, f"/{sid}.mp3", None, False, 60.0, "ready")
    service.db.update_song(sid, language=language, language_source="ai")


class Voice:
    """Smart Voices: half a second of sound, or what it answers when it can't."""

    def __init__(self, fail=None):
        self.said, self.fail = [], fail

    def __call__(self, line, _settings):
        if error := self.fail and self.fail(line):
            raise error
        self.said.append(line.text)
        t = np.arange(12000) / 24000
        out = io.BytesIO()
        sf.write(out, 0.05 * np.sin(2 * np.pi * 200 * t), 24000, format="WAV")
        return out.getvalue()


@pytest.fixture
def quick(service, monkeypatch):
    """One sentence for any song instead of hundreds."""
    service.settings.update({"radio_story_chance": 0})
    monkeypatch.setattr(radio, "general", lambda lang, s: {
        "ident": [f"{radio.station(lang, s)}!"], "time": {"1:00": f"one {lang}"}})
    return service


@pytest.mark.parametrize("hour, minute, fa, en", [
    (11, 20, "ساعت یازده و بیست دقیقه است.", "It's twenty past eleven."),
    (12, 45, "ساعت دوازده و چهل و پنج دقیقه است.", "It's quarter to one."),
    (2, 15, "ساعت دو و ربع است.", "It's quarter past two."),
    (6, 30, "ساعت شش و نیم است.", "It's half past six."),
    (10, 0, "ساعت ده است.", "It's ten o'clock."),
    (11, 35, "ساعت یازده و سی و پنج دقیقه است.", "It's twenty-five to twelve.")])
def test_the_time_is_said_as_people_say_it(hour, minute, fa, en):
    assert (radio.fa_time(hour, minute), radio.en_time(hour, minute)) == (fa, en)


def test_numbers_past_a_hundred():
    assert radio.fa_number(115) == "صد و پانزده" and radio.fa_number(100) == "صد"
    assert radio.en_number(115) == "a hundred and fifteen" and radio.en_number(72) == "seventy-two"


@pytest.mark.parametrize("title, artist, language, out, lang", [
    ("تحمل کن", "Ebi", "fa", ("تحمل کن", "ابی"), "fa"),
    ("Golab [ SnapSong ]", "Shahram Shabpareh", "fa", ("شهرام شب‌پره",), "fa"),
    ("Booye Gandom | داریوش - بوی گندم", "Dariush & Ebi", "fa", ("داریوش و ابی",), "fa"),
    ("Shape Of You", "Ed Sheeran", "en", ("Shape Of You", "Ed Sheeran"), "en"),
    ("إنت عمري - أم كلثوم (Enta Omri)", "Umm Kulthum", "ar", ("Umm Kulthum",), "en"),
    ("Pyruz", "WwW.IRahang.IR", "fa", None, "fa"),
    ("یک آهنگ", "Nobody Known", "fa", None, "fa"),
])
def test_only_names_that_are_sure_are_said(service, title, artist, language, out, lang):
    add(service, "a1", title, artist, language)
    said = radio.song_lines(service.db.song("a1"), language, service.settings,
                            radio.persian_names(service.settings))
    if out is None:
        assert said == {}
        return
    assert {x.lang for x in said.values()} == {lang} and set(said) == {"out", "next"}
    for line in said.values():
        assert all(name in line.text for name in out)
        assert not (lang == "fa" and any(c.isascii() and c.isalpha() for c in line.text))
        assert "|" not in line.text and "[" not in line.text


def test_your_own_spelling_of_a_singer(service):
    service.settings.update({"radio_names": "Nobody Known = هیچ‌کس"})
    add(service, "a1", "یک آهنگ", "Nobody Known")
    said = radio.song_lines(service.db.song("a1"), "fa", service.settings,
                            radio.persian_names(service.settings))
    assert "هیچ‌کس" in said["out"].text


def test_each_sentence_is_spoken_once_and_a_change_speaks_only_what_it_changes(quick):
    add(quick, "a1", "تحمل کن", "Ebi")
    voice = Voice()
    presenter = radio.Presenter(quick, voice)
    assert presenter.tick() == 7  # the chime, 2 for each language, 2 for the song
    assert presenter.status["state"] == "ready" and presenter.status["done"] == 7
    assert presenter.tick() == 0
    before, voice.said = radio.made(quick), []
    quick.settings.update({"radio_name": "Night Radio",
                           "radio_messages": "Happy birthday\nتولدت مبارک"})
    assert presenter.tick() == 3
    assert voice.said == ["Night Radio!", "Happy birthday", "تولدت مبارک"]
    after = radio.made(quick)
    assert len(before - after) == 1  # the old name is gone
    rows = quick.db.conn().execute("SELECT name, voice, model FROM radio_clips").fetchall()
    assert {r["name"] for r in rows} == after - {radio.CHIME}
    assert {(r["voice"], r["model"]) for r in rows} == {("pocket-v2", "pocket-v2"),
                                                        ("af_heart", "fast")}


def test_no_voice_says_so_and_goes_on_later(quick):
    away = [radio.VoiceError("Smart Voices doesn't answer.")]
    presenter = radio.Presenter(quick, Voice(lambda _line: away[0] if away else None))
    presenter.tick()
    assert presenter.status["state"] == "error" and "Smart Voices" in presenter.status["error"]
    assert radio.manifest(quick)["langs"]["fa"]["ident"] == []
    away.clear()
    presenter.tick()
    assert presenter.status["state"] == "ready"


def test_a_sentence_it_refuses_is_left_out_not_the_rest(quick):
    presenter = radio.Presenter(quick, Voice(
        lambda line: radio.Refused("no") if line.text == "one fa" else None))
    presenter.tick()
    said = radio.manifest(quick)["langs"]
    assert said["fa"]["time"] == {} and said["en"]["time"] and presenter.status["state"] == "ready"


def test_clips_are_as_loud_as_each_other():
    t = np.arange(24000) / 24000
    for level in (0.02, 0.5):
        sound = radio.levelled(level * np.sin(2 * np.pi * 200 * t), 24000)
        assert 20 * np.log10(np.sqrt(np.mean(sound ** 2))) == pytest.approx(-17, abs=1)


def test_the_pages_get_the_clips(quick):
    add(quick, "a1", "تحمل کن", "Ebi")
    radio.Presenter(quick, Voice()).tick()
    client = TestClient(server.create_app(quick, start_pipeline=False))
    said = client.get("/api/radio").json()
    got = client.get(f"/radio/{said['songs']['a1']['out']}")
    assert got.status_code == 200 and got.headers["content-type"] == "audio/mpeg"
    assert client.get("/radio/0123456789abcdef.mp3").status_code == 404
    assert client.get("/radio/karaoke.db").status_code == 404
    assert client.get("/api/radio/presenter").json()["state"] == "idle"
    assert client.get("/api/radio/weather").status_code == 503  # no web player to ask
    quick.settings.update({"radio_on": False})
    assert client.get("/api/radio").json()["on"] is False


def test_the_website_gets_every_clip_it_names_and_is_published_again_for_a_new_one(quick):
    presenter = radio.Presenter(quick, Voice())
    presenter.tick()
    files, catalog, _ = web.songs_files(quick)
    said = json.loads(catalog.data)["radio"]
    assert {f.key for f in files if f.key.startswith("radio/")} == \
        {f"radio/{n}" for n in radio.named(said)} != set()
    was = web.library_mark(quick)
    presenter.tick()
    assert web.library_mark(quick) == was
    quick.settings.update({"radio_messages": "Hello"})
    presenter.tick()
    assert web.library_mark(quick) != was


# ---------- static/radio.js --------------------------------------------------------------
def js(code, **data):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed: cannot run the page's JavaScript")
    run = f"""import * as radio from {json.dumps((STATIC / "radio.js").as_uri())};
const data = JSON.parse(process.argv[1]);
console.log(JSON.stringify((() => {{ {code} }})()));"""
    out = subprocess.run([node, "--input-type=module", "-e", run, json.dumps(data)],
                         capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(out.stdout)


def test_the_pages_defaults_are_the_settings():
    defaults = {f.key: f.default for f in FIELDS}
    page = js("return radio.DEFAULTS;")
    assert page == {k: defaults[k] for k in page}
    assert set(page) == {k for k in web.PLAYER_SETTINGS if k.startswith("radio_")}


def test_the_presenter_starts_after_the_last_word():
    lines = [{"words": [{"end": 10}, {"end": 150}]}, {"words": []}]
    at = "return radio.talkTime(data.lines, data.offset, 1.5, data.duration);"
    assert js(at, lines=lines, offset=500, duration=200) == 152
    assert js(at, lines=lines, offset=0, duration=152) is None  # the song is over by then
    assert js(at, lines=[], offset=0, duration=200) is None


def test_the_time_to_five_minutes():
    code = "return data.map(([h, m]) => radio.timeClip(new Date(2026, 0, 1, h, m)));"
    node_data = [[0, 2], [0, 4], [11, 58], [13, 33], [23, 59]]
    run = code.replace("data.map", "data.times.map")
    assert js(run, times=node_data) == ["12:00", "12:05", "12:00", "1:35", "12:00"]


RADIO = {"on": True, "chime": "chime", "messages": ["m1", "m2"],
         "langs": {"fa": {"ident": ["fa-id"], "hello": {"morning": "fa-hello"},
                          "next": ["fa-next"], "time": {"9:00": "fa-9"},
                          "sky": {"rain": "fa-rain"}, "temp": {"-3": "fa-cold"}},
                   "en": {"ident": ["en-id"], "hello": {}, "next": ["en-next"], "time": {},
                          "sky": {}, "temp": {}}},
         "songs": {"a": {"lang": "fa", "out": "a-out", "next": "a-next"},
                   "b": {"lang": "en", "out": "b-out", "next": "b-next"}, "c": {"lang": "fa"}}}


def said(n, song="a", next="b", radio=RADIO, **cfg):
    return js("""const cfg = { ...radio.DEFAULTS, ...data.cfg };
return radio.breakClips({ n: data.n, song: data.song, next: data.next, radio: data.radio, cfg,
  now: new Date(2026, 0, 1, 9, 1), weather: { sky: "rain", temp: -3 } }).map((x) => x.clip);""",
              n=n, song=song, next=next, radio=radio, cfg=cfg)


def test_what_is_said_between_two_songs():
    assert said(0) == ["a-out", "chime", "fa-hello", "b-next"]
    assert said(1) == ["a-out", "b-next"]
    assert said(2) == ["a-out", "chime", "fa-id", "fa-9", "m1", "b-next"]
    assert said(5) == ["a-out", "fa-9", "fa-rain", "fa-cold", "m2", "b-next"]
    assert said(0, radio_chime=False) == ["a-out", "fa-hello", "b-next"]


def test_songs_without_names_still_hear_the_station():
    assert said(1, song="c", next="c") == ["chime", "fa-id", "fa-next"]


def test_nothing_is_said_when_the_presenter_is_off_or_never_spoke():
    assert said(0, radio={"on": False, "langs": {}, "messages": [], "songs": {}}) == []
    quiet = RADIO | {"on": False}
    assert said(0, radio=quiet) == []


def test_pronunciation_change_uses_artist_and_swaps_only_complete_persian_batch(quick):
    add(quick, "a1", "تحمل کن", "Ebi")
    voice = Voice()
    presenter = radio.Presenter(quick, voice)
    presenter.tick()
    original = radio.manifest(quick)
    assert radio.plan(quick).clips[original["songs"]["a1"]["out"]].artist == "ابی"
    presenter.revision = lambda s: ("a" * 64, "model1")
    voice.fail = lambda line: radio.VoiceError("offline") if line.artist else None
    assert presenter.tick() == 2
    assert presenter.status["state"] == "error"
    assert radio.manifest(quick) == original
    voice.fail = None
    assert presenter.tick() == 2
    new = radio.manifest(quick)
    assert new["langs"]["en"] == original["langs"]["en"]
    assert new["langs"]["fa"] != original["langs"]["fa"]
    assert new["songs"]["a1"]["out"] != original["songs"]["a1"]["out"]
    assert presenter.tick() == 0
    assert radio.active_revision(quick) == "a" * 64


def test_smart_voices_gets_radio_context_only_for_persian(service, monkeypatch):
    requests = []

    def request(req, timeout):
        requests.append(json.loads(req.data))
        return io.BytesIO(b"audio")

    monkeypatch.setattr(radio.urllib.request, "urlopen", request)
    radio.speak(radio.Line("fa", "از معین", "معین"), service.settings)
    radio.speak(radio.Line("en", "From Moein"), service.settings)
    assert requests[0]["persianArtist"] == "معین"
    assert requests[0]["persianProfile"] == "radio"
    assert "persianArtist" not in requests[1] and "persianProfile" not in requests[1]


def test_tv_share_qr_uses_configured_public_url_only(service):
    add(service, "a1", "آهنگ", "Ebi")
    client = TestClient(server.create_app(service, start_pipeline=False))
    assert client.get("/api/songs/missing/share").status_code == 404
    assert client.get("/api/songs/a1/share").status_code == 503
    service.settings.update({"web_url": "https://karaoke.example/"})
    data = client.get("/api/songs/a1/share?url=https://unexpected.example/").json()
    assert data["url"] == "https://karaoke.example/#/play/a1"
    assert "<svg" in data["qr"] and "<path" in data["qr"]


def test_mid_batch_change_never_reuses_mixed_pronunciations(quick):
    presenter = radio.Presenter(quick, Voice())
    presenter.tick()
    before = radio.made(quick)
    revisions = iter(["a", "b"])
    presenter.revision = lambda s: (next(revisions) * 64, "dorna")
    assert presenter.tick() == 2
    assert presenter.status["state"] == "error"
    assert radio.made(quick) == before and radio.active_revision(quick) == ""
    presenter.revision = lambda s: ("a" * 64, "dorna")
    assert presenter.tick() == 2
    assert radio.active_revision(quick) == "a" * 64


def test_stories_are_sourced_matched_to_the_recording_and_only_published_when_ready(quick):
    quick.settings.update({"radio_story_chance": 100})
    add(quick, "a", "فرنگیس", "Siavash Ghomayshi")
    add(quick, "b", "فرنگیس", "Nobody")
    add(quick, "c", "طلوع", "سیاوش قمیشی")
    add(quick, "d", "طلوع", "Siavash Ghomayshi", "en")
    assert not radio.manifest(quick)["songs"]["a"].get("stories")
    radio.Presenter(quick, Voice()).tick()
    p = radio.plan(quick)
    songs = radio.manifest(quick)["songs"]
    exact, general = (songs[k]["stories"] for k in ("a", "c"))
    assert all(x["source"].startswith("https://") for x in exact + general)
    assert all("فرنگیس" in p.clips[x["clip"]].text for x in exact)
    assert all("فرنگیس" not in p.clips[x["clip"]].text for x in general)
    assert not songs["b"].get("stories") and not songs["d"].get("stories")
    assert exact[0]["clip"] in set(radio.named(radio.manifest(quick, {"a"})))
    assert exact[0]["clip"] not in set(radio.named(radio.manifest(quick, {"c"})))


def test_radio_stories_take_the_place_of_the_back_announcement_and_do_not_repeat():
    assert js("""
    const cfg = {...radio.DEFAULTS, radio_story_chance: 100};
    data.songs.a.stories = [{clip:"story1"}, {clip:"story2"}];
    const pick = (heard) => radio.breakClips({n:1, song:"a", next:"b", radio:data, cfg,
        heard, random:()=>0}).map(x=>x.clip);
    const picks = [pick([]), pick(["story1"]), pick(["story1", "story2"])];
    cfg.radio_story_chance = 0;
    return [...picks, pick([])];
    """, **RADIO) == [["story1", "b-next"], ["story2", "b-next"], ["a-out", "b-next"],
                     ["a-out", "b-next"]]


def test_music_pauses_swell_between_sentences_and_fade_after_the_last():
    result = js("""
    const sounds = ["out","chime","ident","next"].map(what=>({what,buffer:{duration:2}}));
    const opts = {...radio.DEFAULTS, radio_duck_seconds:1, radio_music_gap:2,
                  radio_music_peak:70, radio_fade_seconds:2, radio_music_level:20};
    const p = radio.talkPlan(sounds,opts);
    return [p,radio.bedStart(100,15,p.duration),radio.bedStart(100,14,p.duration),
      radio.bedStart(100,35,p.duration,[[0,28],[62,68]]),radio.bedStart(5,0,p.duration),
      radio.bedStart(100,20,p.duration,[[0,100]])];
    """)
    plan, *positions = result
    assert plan["starts"] == [1, 5, 7, 11]
    assert plan["duration"] == 15
    assert plan["gains"] == [[1, .2], [3, .2], [4, .7], [5, .2], [9, .2], [10, .7],
                             [11, .2], [13, .2], [14, .7], [15, 0]]
    assert positions == [None, 42.5, 6.5, 0, None]


def test_a_quiet_tail_and_gaps_in_the_instrumental_do_not_count_as_music(quick):
    from karaoke import visuals

    add(quick, "a", "Song", "Artist", "en")
    d = quick.song_dir("a")
    d.mkdir(exist_ok=True, parents=True)
    levels = d / "levels.bin"
    music = bytes([100, 90, 90, 0, 0, 100, 90, 90, 1, 0])
    levels.write_bytes(visuals.HEADER.pack(visuals.MAGIC, 1, 1, len(music)) + music +
                       bytes([255] * len(music)))
    assert radio.manifest(quick)["songs"]["a"]["music"] == [[0, 3], [5, 8]]
    # Windows can report the same write time twice. Reproduce that on every platform.
    original = levels.stat().st_mtime_ns
    levels.write_bytes(b"partial")
    os.utime(levels, ns=(original, original))
    assert radio.manifest(quick)["songs"]["a"]["musicError"] is True


def test_audio_graph_uses_only_the_instrumental_and_can_cancel_before_advancing():
    assert js("""
    const calls=[], ramps=[], mix=[];
    const gain=log=>({value:1,cancelScheduledValues(){},setValueAtTime(){},
                      linearRampToValueAtTime(v,t){log.push([t,v]);}});
    const ctx={currentTime:10,sampleRate:44100,
      createGain(){return {gain:gain(mix),connect(){},disconnect(){}};},
      createBuffer(){return {name:"end"};},
      createBufferSource(){return {connect(){},
           start(t,offset){calls.push(this);this.at=t;this.offset=offset;},
                                    stop(at){this.stopped=at??true;}};}};
    const sounds=[{what:"out",buffer:{duration:1,name:"out"}},
      {what:"next",buffer:{duration:2,name:"next"}}];
    const plan=radio.talkPlan(sounds,{...radio.DEFAULTS,radio_duck_seconds:1,
        radio_music_gap:2,radio_fade_seconds:2});
    const stop=radio.talk(ctx,sounds,{music:{gain:gain(ramps)},to:{},plan,
      bed:{buffer:{name:"instrumental"},offset:24},done(){throw Error("cancelled");}});
    const starts=calls.map(c=>[c.buffer.name,c.at,c.offset,c.loop]);
    const end=calls[0].stopped;
    stop();
    return [starts,end,ramps,mix.at(-1),calls.every(c=>c.stopped===true),calls.at(-1).onended];
    """) == [[["instrumental", 10, 24, True], ["out", 11, 0, False],
              ["next", 14, 0, False], ["end", 18, 0, False]], 18, [[11, 0]], [18, 0], True, None]
