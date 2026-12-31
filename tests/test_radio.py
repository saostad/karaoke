"""Radio: the presenter's sentences (karaoke/radio.py), and when they are said (static/radio.js)."""

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from karaoke import occasions, radio, server, web
from karaoke.config import FIELDS, SettingsValidationError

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
    service.settings.update({"radio_story_chance": 0, "radio_opening": False,
                             "radio_station_music": False})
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


def test_ravi_marks_mahasti_in_credits_and_stories_without_renaming_the_artist(quick):
    quick.settings.update({"radio_voice_fa": "pokka-ravi", "radio_story_chance": 100})
    add(quick, "12fb8314ee", "هوسباز", "Mahasti")
    add(quick, "duet", "مهستی و من", "مهستی و ابی")
    plan = radio.plan(quick)
    single = plan.songs["12fb8314ee"]
    for role in ("next", "out"):
        line = plan.clips[single[role]]
        assert "هوسباز" in line.text and "مَهَسْتی" in line.text
        assert line.artist == "مهستی"
        duet = plan.clips[plan.songs["duet"][role]]
        assert "مهستی و من" in duet.text and "مَهَسْتی و اِبّی" in duet.text
    assert single["stories"]
    for story in single["stories"]:
        line = plan.clips[story["clip"]]
        assert "مَهَسْتی" in line.text and "مهستی" not in line.text
        assert line.artist == "مهستی"


def test_ravi_links_the_title_and_marks_moein_without_changing_the_metadata(quick):
    quick.settings.update({"radio_voice_fa": "pokka-ravi", "radio_story_chance": 100})
    add(quick, "6debe4a1bc", "رویا", "Moein")
    plan = radio.plan(quick)
    song = plan.songs["6debe4a1bc"]
    intro, recap = (plan.clips[song[slot]] for slot in ("next", "out"))
    assert intro.text == "حالا، ترانه‌ی رویا را با صدایِ مُعِین می‌شنویم."
    assert recap.text == "«رویا» را شنیدید، از مُعِین."
    assert intro.artist == recap.artist == "معین"
    assert radio.presenter_text(intro, quick.settings, 0) == (
        "حالا، ترانه‌ی رویا را با صدایِ مُئین می‌شنویم.")
    assert "از مُئین" in radio.presenter_text(recap, quick.settings, 0)
    ordinary = radio.Line("fa", "زمان معین است.")
    assert radio.presenter_text(ordinary, quick.settings, 0) == ordinary.text
    assert song["stories"]
    assert all("مُعِین" in plan.clips[i["clip"]].text for i in song["stories"])

    names = radio.persian_names(quick.settings)
    variants = set()
    for i in range(20):
        track = {"id": str(i), "title": "Royaa | معین - رویا", "artist": "Moein"}
        line = radio.song_lines(track, "fa", quick.settings, names)["next"]
        assert "ترانه‌ی رویا" in line.text and "مُعِین" in line.text
        variants.add(line.text)
    assert len(variants) == 4
    duet = {"id": "test", "artist": "Moein & Siavash Ghomayshi", "title": "معین و من"}
    for line in radio.song_lines(duet, "fa", quick.settings, names).values():
        assert "مُعِین و سیاوش قُمیشی" in line.text and "معین و من" in line.text
        assert line.artist == "معین و سیاوش قمیشی"
    quick.settings.update({"radio_voice_fa": "mana-dariush"})
    assert radio.presenter_text(intro, quick.settings, 0) == intro.text
    assert "ترانهٔ «رویا» را با صدای معین" in radio.song_lines(
        quick.db.song("6debe4a1bc"), "fa", quick.settings, names)["next"].text


def test_persian_new_year_greetings_end_the_phrase_on_no():
    messages = occasions.messages("fa", "رادیو دورنا")
    for key in ("new-year-eve-2", "new-year", "new-year-2", "nowruz-eve", "nowruz-3"):
        assert "سالِ نُو مبارک" in messages[key]
    assert "میلادی" in messages["new-year-eve-2"]
    assert "میلادی" in messages["new-year"]


def test_black_cats_is_one_band_in_the_intro_recap_and_story(quick):
    quick.settings.update({"radio_voice_fa": "pokka-ravi", "radio_story_chance": 100})
    add(quick, "cats", "Naz", "Black Cats")
    plan = radio.plan(quick)
    song = plan.songs["cats"]
    assert plan.clips[song["out"]].text == "این ترانه از گروهِ بْلَکْ کَتْسْ بود."
    assert song["stories"]
    for key in (song["next"], song["out"], song["stories"][0]["clip"]):
        line = plan.clips[key]
        assert line.artist == "بلک کتس"
        assert "گروهِ بْلَکْ کَتْسْ" in line.text
    names = radio.persian_names(quick.settings)
    track = {"id": "1", "artist": "بلک کتس", "title": "بلک کتس و من"}
    for line in radio.song_lines(track, "fa", quick.settings, names).values():
        assert "بلک کتس و من" in line.text and "گروهِ بْلَکْ کَتْسْ" in line.text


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


def test_a_mix_switch_during_upload_keeps_the_selected_files_until_the_next_tick(quick):
    presenter = radio.Presenter(quick, Voice())
    presenter.tick()
    previous = set(radio.named(radio.manifest(quick)))
    sent = {}

    class Publishing:
        host = "test"

        def files(self):
            # After the catalog was built, before the publisher reads its MP3s.
            quick.settings.update({"radio_presence_db": 0})
            presenter.tick()
            return {}

        def put(self, f):
            sent[f.key] = f.read()

    web.publish(quick, Publishing())
    assert set(radio.named(json.loads(sent["catalog.json"])["radio"])) == previous
    assert all(sent["radio/" + name] for name in previous)
    current = set(radio.named(radio.manifest(quick)))
    assert previous - current
    presenter.tick()
    assert radio.made(quick) == current


# ---------- static/radio.js --------------------------------------------------------------
def js(code, **data):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed: cannot run the page's JavaScript")
    run = f"""import * as radio from {json.dumps((STATIC / "radio.js").as_uri())};
const data = JSON.parse(process.argv[1]);
console.log(JSON.stringify(await (async () => {{ {code} }})()));"""
    out = subprocess.run([node, "--input-type=module", "-e", run, json.dumps(data)],
                         capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(out.stdout)


def test_the_pages_defaults_are_the_settings():
    defaults = {f.key: f.default for f in FIELDS}
    page = js("return radio.DEFAULTS;")
    assert page == {k: defaults[k] for k in page}
    assert set(page) == {k for k in web.PLAYER_SETTINGS if k.startswith("radio_")}


def test_radio_preloads_but_never_interrupts_a_song_even_with_early_or_missing_lyrics():
    app = (STATIC / "app.js").read_text("utf-8")
    start = app.index("  radioTimer = setInterval")
    handlers = app[start:app.index("  player.onerror =", start)]
    result = js("""
    const run = async lines => {
      const player = {duration:200, time:109, playing:true};
      const cfg = {...radio.DEFAULTS, radio_talk_after:1.5}, offsetMs = 500;
      const autoNext = true, radioOn = () => true, panels = () => [], recorder = null;
      const leaving = false;
      const events = [];
      let radioTimer, radioBreak, talking, tick;
      const setInterval = fn => { tick = fn; };
      const planBreak = () => { events.push("load"); return {next:"next"}; };
      const startTalk = async plan => { events.push("speak"); return true; };
      """ + handlers + """
      tick();
      const early = [...events];
      player.time = 110; tick();
      if (events.length !== 1) throw Error("Not preloaded 90 seconds before the end");
      for (player.time of [152, 170, 195, 199.99, 200]) tick();
      const beforeEnd = [...events];
      player.playing = false;
      await player.onended();
      return [early, beforeEnd, events];
    };
    return [await run([{words:[{end:150}]}]), await run([])];
    """)
    assert result == [[[], ["load"], ["load", "speak"]]] * 2


def test_player_waits_for_the_last_vocal_sample_even_when_the_music_ends_first():
    app = (STATIC / "app.js").read_text("utf-8")
    start = app.index("  tracksAt(")
    method = app[start:app.index("\n  }", start) + 4]
    assert js("""
    const events = [];
    const p = {playing:true, time:9.9, duration:10,
      buffers:{instrumental:{duration:9.9}, vocals:{duration:10}},
      ctx:{createBufferSource:()=>({start(){},connect(){}}),createGain:()=>({connect(){}})},
      stopSources(){ events.push("stop"); }, onended(){ events.push("end"); },
      """ + method + """
    };
    const [music,voice] = p.tracksAt(0,0);
    music.onended?.();
    const before = [...events];
    p.time = 10;
    voice.onended?.();
    return [before,events];
    """) == [[], ["stop", "end"]]


def test_the_time_to_five_minutes():
    code = "return data.map(([h, m]) => radio.timeClip(new Date(2026, 0, 1, h, m)));"
    node_data = [[0, 2], [0, 4], [11, 58], [13, 33], [23, 59]]
    run = code.replace("data.map", "data.times.map")
    assert js(run, times=node_data) == ["12:00", "12:05", "12:00", "1:35", "12:00"]


def test_greetings_are_optional_bilingual_recordings(service):
    plan = radio.plan(service)
    for lang in ("fa", "en"):
        greetings = plan.langs[lang]["occasions"]
        # Every message has a day, and every day's messages exist.
        assert set(greetings) == {k for keys in occasions.days(2026).values() for k in keys}
        assert all(plan.clips[file].lang == lang for file in greetings.values())
        assert ("یلدا" if lang == "fa" else "Yalda") in plan.clips[greetings["yalda"]].text
    assert not any(x["occasions"] for x in radio.manifest(service)["langs"].values())
    assert radio.manifest(service)["days"]
    service.settings.update({"radio_occasions": False})
    assert not radio.manifest(service)["days"]
    assert not any(x["occasions"] for x in radio.plan(service).langs.values())


def test_station_opening_and_hourly_welcome_share_one_recording(quick, monkeypatch):
    quick.settings.update({"radio_opening": True, "radio_language": "Persian"})
    monkeypatch.setattr(radio, "general", lambda *_: {"hello": {"morning": "صبح بخیر."}})
    voice = Voice()
    presenter = radio.Presenter(quick, voice)
    presenter.tick()
    assert voice.said.count("صبح بخیر.") == 1
    clips = radio.manifest(quick)["langs"]["fa"]
    assert sf.info(quick.radio_dir / clips["hello"]["morning"]).channels == 1
    assert sf.info(quick.radio_dir / clips["openings"]["morning"]).channels == 2


def test_all_players_use_the_same_music_and_welcome_for_each_hour(service):
    fixture = json.loads(Path(__file__).with_name("radio_schedule.json").read_text("utf-8"))
    moods = {str(i): {"e": i, "t": 70 + i, "r": i} for i in range(12)}
    assert radio.schedule(service.settings, moods) == fixture["schedule"]
    p = radio.plan(service)
    evening = p.clips[p.langs["fa"]["hello"]["evening"]]
    assert evening.text.endswith("بهتون خوش بگذره.")
    for lang in ("fa", "en"):
        for part in radio.PARTS:
            speech = p.clips[p.langs[lang]["openings"][part]]
            assert speech.opening and speech.text == p.clips[p.langs[lang]["hello"][part]].text
            assert p.takes[p.langs[lang]["openings"][part]] == p.takes[p.langs[lang]["hello"][part]]
    assert js("""
      const songs = Array.from({length:12}, (_, i) => ({id:String(i)}));
      const openings = Object.fromEntries(data.schedule.map(s => [s.part, s.part]));
      const station = {...data, on:true, langs:{fa:{openings,hello:openings}},
                       messages:[], songs:{a:{lang:"fa"}}};
      return data.hours.map(hour => {
        const slot = radio.radioSlot(station, hour);
        const hello = radio.breakClips({n:1, song:"a", radio:station, cfg:radio.DEFAULTS,
            opened:true, newSlot:true, now:new Date(2026, 0, 1, hour)});
        return [radio.openingClip(station,"a",hour), radio.radioPool(slot,songs).map(s=>s.id),
                hello.map(c=>c.clip)];
      });
    """, **fixture) == [[s["part"], s["ids"], [s["part"]]]
                        for i in fixture["expected"] for s in [fixture["schedule"][i]]]
    for invalid in ["1=20", "1=30, 2=20, 1=50, 18=60, 21=20", "2=101, 5=10, 7=10, 8=5, 24=10"]:
        with pytest.raises(SettingsValidationError):
            service.settings.update({"radio_schedule": invalid})
    service.settings.update({"radio_schedule": "6=0,10=50,14=80,18=60,20=90",
                             "radio_pool_percent": 50})
    first = radio.schedule(service.settings, moods)[0]
    assert first["hour"] == 6 and first["ids"] == list("012345")


def test_every_measured_song_gets_a_slot_as_the_library_grows(service):
    moods = {str(i): {"e": i, "t": 65 + i, "r": i} for i in range(100)}
    for new in (26, 98):
        moods[f"added{new}"] = moods[str(new)]
        slots = radio.schedule(service.settings, moods)
        assert {sid for slot in slots for sid in slot["ids"]} == set(moods)
    assert "added98" in slots[0]["ids"]
    assert "added26" in slots[3]["ids"]


def test_ready_upload_does_not_replace_the_mini_player_radio_or_open_later():
    app = (STATIC / "app.js").read_text("utf-8")
    added = app[app.index("function openWhenReady("):app.index("async function addLink(")]
    result = js("""
      const PHONE_APP = false, session = {}, location = {hash: "#/songs"};
      const sessionGet = k => session[k], sessionSet = (k, v) => session[k] = v;
      const getSettings = async () => ({values: {open_player_when_ready: true}}), toast = () => {};
      let activePlayer = {id: "playing"}, radioOn = () => true;
      const songs = [{id: "new", status: "processing"}];
      """ + added + """
      openWhenReady(songs);
      await openProcessedSong(songs);
      const pending = session.openWhenReady;
      songs[0].status = "ready";
      await openProcessedSong(songs);
      activePlayer = null;
      await openProcessedSong(songs);
      const after = location.hash;
      openWhenReady(songs);
      await openProcessedSong(songs);
      return [pending, after, location.hash];
    """)
    assert result == ["new", "#/songs", "#/play/new"]


def test_open_tab_revalidates_the_radio_and_includes_new_songs_without_restarting():
    app = (STATIC / "app.js").read_text("utf-8")
    mix = app[app.index("let mixing ="):app.index("function startMix(")]
    result = js("""
      const {radioPool, radioSlot} = radio;
      const {djQueue, shuffleQueue} = await import(data.home);
      const {webServer} = await import(data.web);
      const TV=true, PHONE_APP=false, activePlayer=null, recentIds=()=>[];
      const values={dj_variety:2, dj_artist_gap:1}, getSettings=async()=>({values});
      let version=1, requests=0, validated=0, order, orderRevision=0;
      const api=webServer(async (path,opts) => {
        if(path!=="/catalog.json") throw new Error(path);
        requests++;
        const tag='"'+version+'"';
        if(opts?.headers?.["If-None-Match"]===tag) {
          validated++; return new Response(null,{status:304});
        }
        const ids=version===1?["a","b"]:["a","b","new"];
        const songs=ids.map(id=>({id,status:"ready",mood:{e:50,t:90,r:50,p:50,h:50,b:50,v:50}}));
        const station={schedule:[{hour:0,part:"morning",ids}]};
        return new Response(JSON.stringify({songs,settings:values,singers:[],languages:[],
          radio:station}),{headers:{ETag:tag}});
      });
      const radioOn=()=>true, session={}, sessionSet=(k,v)=>session[k]=v, sessionGet=k=>session[k];
      const saveOrder=ids=>{order=ids;orderRevision++}, startMix=s=>saveOrder(s.map(x=>x.id));
      const report=e=>{throw e};
      """ + mix + """
      const list=(await api("/api/songs")).songs;
      await playMix("radio",list,list);
      const playing=order[0];
      const refresh=async()=>tuneRadio(playing,
        await api("/api/radio",{refreshCatalog:true}),values);
      await refresh();
      version++;
      await refresh();
      await refresh();
      return [order[0]===playing, [...order].sort(), orderRevision, requests, validated];
    """, home=(STATIC / "home.js").as_uri(), web=(STATIC / "web.js").as_uri())
    assert result == [True, ["a", "b", "new"], 2, 4, 2]


def test_radio_retunes_in_place_and_keeps_the_announced_order():
    app = (STATIC / "app.js").read_text("utf-8")
    mix = app[app.index("let mixing ="):app.index("function startMix(")]
    result = js("""
      const {radioPool, radioSlot} = radio;
      const {djQueue, shuffleQueue} = await import(data.home);
      const TV = true, PHONE_APP = false, activePlayer = null, recentIds = () => ["old"];
      const values = {dj_variety: 2, dj_artist_gap: 1};
      const getSettings = async () => ({values}), radioOn = () => true;
      const session = {}, sessionSet = (key,value) => session[key] = value;
      const sessionGet = key => session[key] ?? null;
      let orderRevision = 0, order;
      const saveOrder = ids => { order = ids; orderRevision++; };
      const startMix = songs => saveOrder(songs.map(s => s.id));
      const songs = ["old","a","b","c","d","excluded"].map(id=>({id,status:"ready"}));
      const moods = Object.fromEntries(songs.map(({id}) =>
        [id,{e:50,t:90,r:50,p:50,h:50,b:50,v:50}]));
      const station = {schedule:[{hour:0,part:"morning",ids:["a","b"]}]};
      const api = async path => path === "/api/radio" ? station : {moods,songs};
      const report = e => {throw e;};
      """ + mix + """
      await playMix("radio", songs.slice(0,-1), songs);
      const first = [order.slice(0,2).sort(), order.slice(2).sort()], playing = order[0];
      station.schedule = [{hour:0,part:"noon",ids:["c","d","excluded"]}];
      await tuneRadio(playing,station,values);
      await tuneRadio(playing,station,values);
      return [first, order[0] === playing, order.slice(1,3).sort(), order.includes("excluded"),
        order.length, orderRevision, session.radioSlot];
    """, home=(STATIC / "home.js").as_uri())
    # The rest of the selection follows this period's songs.
    assert result == [[["a", "b"], ["c", "d", "old"]], True, ["c", "d"], False, 5, 2, "noon"]


def test_special_days_fall_on_the_right_dates():
    found = {**occasions.days(2024), **occasions.days(2026)}
    assert found["2026-12-24"] == ["christmas-eve", "christmas-eve-2"]
    assert found["2026-12-25"] == ["christmas", "christmas-2", "christmas-3"]
    assert "2026-12-26" not in found
    firsts = {day: keys[0] for day, keys in found.items()}
    for day, key in {
        "2026-12-31": "new-year-eve", "2027-01-01": "new-year", "2026-12-21": "yalda",
        "2027-03-17": "nowruz-near", "2027-03-20": "nowruz-eve", "2027-03-21": "nowruz",
        "2027-03-22": "eid", "2027-04-01": "eid", "2027-04-02": "sizdah",
        "2025-03-21": "nowruz", "2024-03-20": "nowruz", "2025-12-21": "yalda",
        "2024-12-20": "yalda", "2027-03-16": "suri", "2025-03-18": "suri",
        "2024-03-12": "suri",  # Nowruz itself is a Wednesday
        "2026-05-10": "mother", "2026-06-21": "father", "2026-11-26": "thanksgiving",
    }.items():
        assert firsts[day] == key, day
    assert occasions.nowruz(2020).day == occasions.nowruz(2028).day == 20


def test_special_day_messages_take_turns_even_when_the_language_changes():
    result = js("""
      const station = data.station;
      station.days = {"2026-12-05": ["x", "x-2"]};
      station.langs.fa.occasions = {x:"fa-1", "x-2":"fa-2"};
      station.langs.en.occasions = {x:"en-1", "x-2":"en-2"};
      station.songs.a.stories = [{clip:"story"}];
      const play = (n, song, heard, day = "2026-12-05", every = 4) => radio.breakClips({
        n, opened:true, song, next:"b", radio:station, heard, now:new Date(day + "T00:01:00"),
        cfg:{...radio.DEFAULTS, radio_story_chance:100, radio_occasion_every:every}
      }).map(c => c.clip)[0];
      return [play(0, "a", []), play(1, "b", ["fa-1"]), play(3, "b", ["fa-1"]),
              play(7, "a", ["fa-1", "en-2"]), play(3, "a", ["fa-1"], "2026-12-05", 0),
              play(0, "a", [], "2026-12-06")];
    """, station=RADIO)
    assert result == ["fa-1", "b-out", "en-2", "story", "story", "story"]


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
    assert said(0) == ["a-out", "fa-hello", "b-next", "chime"]
    assert said(1) == ["a-out", "b-next"]
    assert said(2) == ["a-out", "fa-id", "fa-9", "m1", "b-next", "chime"]
    assert said(5) == ["a-out", "fa-9", "fa-rain", "fa-cold", "m2", "b-next"]
    assert said(0, radio_chime=False) == ["a-out", "fa-hello", "b-next"]


def test_songs_without_names_still_hear_the_station():
    assert said(1, song="c", next="c") == ["fa-id", "fa-next", "chime"]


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


def test_continuous_station_phrase_by_default_and_separate_name_for_echo(service, monkeypatch):
    spoken = []

    def request(req, timeout):
        spoken.append(json.loads(req.data)["text"])
        return io.BytesIO(b"audio")

    monkeypatch.setattr(radio.urllib.request, "urlopen", request)
    s = service.settings
    assert radio.presenter_mix(s).echo == 0
    ident = radio.general("fa", s)["ident"][0]
    assert ident == "شما دارین به رادیو دورنا گوش می‌دین."
    line = radio.Line("fa", ident)
    radio.speak(line, s)
    s.update({"radio_dorna_echo": 100})
    radio.speak(line, s)
    radio.speak(radio.Line("fa", "با رادیو دُرنا."), s)
    radio.speak(radio.Line("fa", "رادیو درناها."), s)
    radio.speak(radio.Line("en", "Radio Dorna."), s)
    assert spoken == [ident, "شما دارین به رادیو، دورنا گوش می‌دین.",
                      "با رادیو، دُرنا.", "رادیو درناها.", "Radio Dorna."]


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


def test_each_story_includes_its_own_follow_up():
    # The players choose one entry at random. A separate entry isn't a second sentence.
    rows = json.loads(radio.NAMES_FILE.with_name("radio_stories.json").read_text("utf-8"))
    for row in rows:
        for lang in ("fa", "en"):
            for story in row.get(lang, []):
                assert story.endswith("."), (row["artist"], story)
                sentences = re.split(r"[.?!؟]\s+", story[:-1])
                assert len(sentences) >= 2 and all(s.strip() for s in sentences), story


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


def test_dialogues_render_both_presenters_in_one_clip_and_refresh_on_voice_change(quick):
    assert "dialogues" not in radio.plan(quick).langs["fa"]
    quick.settings.update({"radio_dialogue_every": 5})
    with pytest.raises(SettingsValidationError):
        quick.settings.update({"radio_cohost_fa": quick.settings["radio_voice_fa"]})
    mix = radio.active_mix(quick)
    plan = radio.plan(quick, mix=mix)
    names = plan.langs["fa"]["dialogues"]
    assert len(set(names)) == len(radio.DIALOGUES)
    assert "dialogues" not in plan.langs["en"]
    assert not radio.manifest(quick)["langs"]["fa"]["dialogues"]
    calls = []
    sound = Voice()

    def record(line, settings):
        calls.append(line.voice or settings["radio_voice_fa"])
        return sound(line, settings)

    name = names[0]
    line = plan.clips[name]
    presenter = radio.Presenter(quick, record)
    quick.radio_dir.mkdir(exist_ok=True)
    presenter.make(name, line, plan.takes[name], mix)
    assert calls == [quick.settings["radio_cohost_fa"], quick.settings["radio_voice_fa"],
                     quick.settings["radio_cohost_fa"]]
    assert sound.said == [text for _, text in line.turns]
    assert radio.manifest(quick)["langs"]["fa"]["dialogues"] == [name]
    quick.settings.update({"radio_cohost_fa": "another"})
    renamed = radio.plan(quick, mix=mix).langs["fa"]["dialogues"]
    assert set(names).isdisjoint(renamed)
    quick.settings.update({"radio_dialogue_pause": 0.4})
    assert set(renamed).isdisjoint(radio.plan(quick, mix=mix).langs["fa"]["dialogues"])


def test_dialogue_slots_respect_language_occasions_history_and_the_station_ending():
    assert js("""
    const cfg = {...radio.DEFAULTS, radio_dialogue_every: 2, radio_story_chance: 100};
    data.langs.fa.dialogues = ["duet1", "duet2"];
    data.langs.fa.occasions = {yalda:"yalda"};
    data.songs.a.stories = [{clip:"story"}];
    data.beds = ["bed"];
    data.endings = {bed:"end"};
    data.days = {"2026-12-21": ["yalda"]};
    const pick = (heard=[], song="a", day="2026-12-20") => radio.breakClips({
      n:1, song, next:"b", radio:data, cfg, heard,
      now:new Date(day + "T12:00:00"), random:()=>0}).map(x=>x.clip);
    const result = [pick(), pick(["duet1"]), pick(["duet1","duet2"]),
                    pick([], "a", "2026-12-21"), pick([], "b")];
    cfg.radio_dialogue_every = 0;
    return [...result, pick()];
    """, **RADIO) == [[x, "b-next", "end"] for x in
                      ("duet1", "duet2", "story", "yalda", "b-out", "story")]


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
    return [p,radio.bedStart(100,p.duration),radio.bedStart(100,p.duration,[[0,28],[62,68]]),
      radio.bedStart(5,p.duration),radio.bedStart(100,p.duration,[[0,100]])];
    """)
    plan, *positions = result
    assert plan["starts"] == [1, 5, 7, 11]
    assert plan["duration"] == 15
    assert plan["gains"] == [[1, .2], [3, .2], [4, .7], [5, .2], [9, .2], [10, .7],
                             [11, .2], [13, .2], [14, .7], [15, 0]]
    assert positions == [42.5, 6.5, 0, 42.5]


def test_radio_edit_waits_for_a_vocal_gap_after_the_skipped_intro(quick):
    from karaoke import visuals

    add(quick, "a", "Song", "Artist", "en")
    quick.settings.update({"radio_skip_intro": True, "skip_intro_seconds": 17})
    quick.db.save_lyrics("a", {"lines": [{"words": [{"start": 27, "end": 28, "text": "Hi"}]}]},
                         "human", None, None, None)
    quick.db.update_song("a", duration=240, offset_ms=500)
    d = quick.song_dir("a")
    d.mkdir(exist_ok=True, parents=True)
    # 10.5 s skipped. Ignore the early gap and a short breath. The music
    # stays loud underneath the vocal pause even after 3 minutes of airplay.
    voice = bytearray([200] * 480)
    for i, j in [(360, 370), (382, 383), (388, 404)]:
        voice[i:j] = bytes(j - i)
    (d / "levels.bin").write_bytes(visuals.HEADER.pack(visuals.MAGIC, 2, 1, len(voice)) +
                                   bytes([220] * len(voice)) + voice)

    def cue():
        return radio.manifest(quick)["fades"].get("a")

    assert cue() == [194000, 198000]
    quick.settings.update({"radio_skip_intro": False})
    assert cue() == [180000, 184000]
    quick.settings.update({"radio_song_seconds": 211})
    assert cue() is None  # sustained vocals through the ending
    quick.settings.update({"radio_song_seconds": 0})
    assert cue() is None


def test_radio_closes_only_a_quiet_tail_even_without_a_song_limit(quick):
    from karaoke import visuals

    add(quick, "a", "Song", "Artist", "en")
    quick.settings.update({"radio_song_seconds": 0})
    path = quick.song_dir("a") / "levels.bin"
    path.parent.mkdir(exist_ok=True, parents=True)
    # A silent gap, a quiet last word on just one band, then four seconds of hiss.
    levels = np.full((2, 600, 4), 8, np.uint8)
    levels[0, :500] = 200
    levels[1, 550:560, 2] = 60
    path.write_bytes(visuals.HEADER.pack(visuals.MAGIC, 10, 4, 600) + levels.tobytes())

    def cue():
        return radio.manifest(quick)["fades"].get("a")

    assert cue() == [56000, 56250]
    quick.settings.update({"radio_tail_silence_seconds": 5})
    assert cue() is None
    quick.settings.update({"radio_tail_silence_seconds": 1.5, "radio_tail_db": -60})
    assert cue() is None
    quick.settings.update({"radio_tail_db": -52, "radio_tail_fade_ms": 400})
    assert cue() == [56000, 56400]
    quick.settings.update({"radio_tail_silence_seconds": 0})
    assert cue() is None
    quick.settings.update({"radio_tail_silence_seconds": 1.5})
    quick.db.update_song("a", duration=90)
    assert cue() is None  # an incomplete measurement cannot establish the song's end


def test_radio_tail_requires_both_stems_and_preserves_earlier_song_edit(quick):
    from karaoke import visuals

    add(quick, "a", "Song", "Artist", "en")
    path = quick.song_dir("a") / "levels.bin"
    path.parent.mkdir(exist_ok=True, parents=True)
    levels = np.zeros((2, 600, 2), np.uint8)
    levels[0, :580, 1] = 200
    levels[1, :300, 0] = 200
    path.write_bytes(visuals.HEADER.pack(visuals.MAGIC, 10, 2, 600) + levels.tobytes())
    assert radio.manifest(quick)["fades"]["a"] == [58000, 58250]
    quick.settings.update({"radio_song_seconds": 30})
    assert radio.manifest(quick)["fades"]["a"] == [30000, 34000]
    quick.settings.update({"radio_song_seconds": 0})
    for late in (0, 1):
        levels[late, 595, 1] = 100
        path.write_bytes(visuals.HEADER.pack(visuals.MAGIC, 10, 2, 600) + levels.tobytes())
        assert not radio.manifest(quick)["fades"]
        levels[late, 595, 1] = 0
    levels.fill(0)
    path.write_bytes(visuals.HEADER.pack(visuals.MAGIC, 10, 2, 600) + levels.tobytes())
    assert not radio.manifest(quick)["fades"]


def test_fade_needs_music_and_detects_a_single_sustained_vocal_band():
    from karaoke import visuals

    levels = np.zeros((2, 20, 4), np.uint8)
    levels[0] = 180
    levels[0, 4:8] = 0
    levels[1, 8:12, 0] = 220
    data = visuals.HEADER.pack(visuals.MAGIC, 1, 4, 20) + levels.tobytes()
    assert radio.song_fade(data, 4, 4, 8, 55, 70) == [12000, 16000]
    assert radio.song_fade(data, 4, 4, 7, 55, 70) is None
    assert radio.song_fade(data, 16, 4, 0, 55, 70) is None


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
              ["next", 14, 0, False], ["end", 18, 0, False]], 18, [], [18, 0], True, None]


def test_farsi_introductions_finish_the_sentence_and_keep_safe_titles(service):
    names = radio.persian_names(service.settings)
    for title in ("سفر", "Safar ｜ معین - سفر", "Safar | معین - سفر", "Safar", "song.net"):
        for i in range(12):
            song = {"id": str(i), "title": title, "artist": "Moein"}
            line = radio.song_lines(song, "fa", service.settings, names)["next"]
            assert line.artist == "معین" and "معین" in line.text
            assert ("«سفر»" in line.text) == ("سفر" in title)
            assert line.text.endswith(("می‌شنویم.", "گوش می‌کنیم.", "انتخاب کردیم."))
            assert "Safar" not in line.text and "song.net" not in line.text
    song = {"id": "m", "title": "Safar | ابی - سفر", "artist": "Moein"}
    assert "سفر" not in radio.song_lines(song, "fa", service.settings, names)["next"].text


def test_intro_pace_only_changes_the_next_announcement(service):
    add(service, "m", "سفر", "Moein")
    first = radio.plan(service)
    service.settings.update({"radio_intro_pace": 85})
    second = radio.plan(service)
    assert first.songs["m"]["next"] != second.songs["m"]["next"]
    assert first.songs["m"]["out"] == second.songs["m"]["out"]
    assert first.langs == second.langs
    assert second.clips[second.songs["m"]["next"]].speed == .85


def test_station_intro_is_stereo_and_contains_the_selected_voice(quick):
    quick.settings.update({"radio_opening": True, "radio_station_music": True,
                           "radio_name_fa": "رادیو دورنا"})
    p = radio.plan(quick)
    assert len(radio.station_music()) == 3
    assert all(radio.CLIP.fullmatch(name) for name in radio.station_music())
    line = p.clips[p.langs["fa"]["opening"][0]]
    assert line.opening and "رادیو دورنا" in line.text
    quick.settings.update({"radio_name_fa": "رادیو نو"})
    assert p.langs["fa"]["opening"] != radio.plan(quick).langs["fa"]["opening"]
    assert p.langs["en"]["opening"] == radio.plan(quick).langs["en"]["opening"]
    presenter = radio.Presenter(quick, Voice())
    presenter.tick()
    m = radio.manifest(quick)
    assert m["beds"] == list(radio.station_music())
    assert set(m["endings"]) == set(m["beds"])
    assert set(m["endings"].values()) == set(radio.station_endings())
    for bed, ending in m["endings"].items():
        assert sf.info(quick.radio_dir / bed).duration > 120
        assert 1 < sf.info(quick.radio_dir / ending).duration < 3
    assert all((quick.radio_dir / n).read_bytes() == radio.station_music()[n].read_bytes()
               for n in m["beds"])
    music, rate = sf.read(quick.radio_dir / m["langs"]["fa"]["opening"][0])
    assert music.shape == (rate * 10, 2)
    assert not np.allclose(music[:, 0], music[:, 1])
    # The test presenter sings 200 Hz. It must be audible on top of the theme.
    mid = len(music) // 2
    spectrum = np.abs(np.fft.rfft(music[mid - rate // 5:mid + rate // 5, 0]))
    assert spectrum.argmax() == 80
    quick.settings.update({"radio_opening": False, "radio_station_music": False})
    m = radio.manifest(quick)
    assert m["beds"] == [] and "opening" not in m["langs"]["fa"]


def test_tune_in_once_and_line_up_station_music_with_the_end_of_the_break():
    assert js("""
    data.langs.fa.opening=["fa-open"];
    data.langs.en.opening=["en-open"];
    data.beds=["A","B","C"];
    const cfg=radio.DEFAULTS;
    const clips = (n,next) => radio.breakClips({n,song:"a",next,radio:data,cfg,opened:true})
        .map(c=>c.clip);
    return [radio.openingClip(data,"a"),radio.openingClip(data,"b"),
        [0,1,2,3].map(n=>radio.stationBed(data,n)),
        clips(0,"b"),clips(1,"c"),clips(2,"b").includes("chime"),
        [10,24,28].map(d=>radio.stationOffset(24,d)),
        radio.talkPlan([{what:"opening",buffer:{duration:10}}],cfg)];
    """, **RADIO) == ["fa-open", "en-open", ["A", "B", "C", "A"],
                      ["a-out", "b-next"], ["a-out", "fa-next"], False,
                      [14, 0, 20], {"starts": [0], "gains": [], "duration": 10}]


def test_joining_mid_song_waits_until_the_break_and_does_not_layer_two_themes():
    clips, plan = js("""
    data.langs.fa.opening = ["welcome"];
    const cfg = {...radio.DEFAULTS,radio_duck_seconds:1,radio_fade_seconds:2};
    const clips = radio.breakClips({n:0,song:"a",next:"b",radio:data,cfg,joining:true});
    const plan = radio.talkPlan(clips.map(({what},i)=>({what,buffer:{duration:i ? 3 : 10}})),cfg);
    return [clips.map(c=>c.clip),plan];
    """, **RADIO)
    assert clips == ["welcome", "b-next"]
    assert plan["starts"] == [0, 11] and plan["duration"] == 16
    assert plan["bedAt"] == 10
    assert plan["gains"][0] == [11, .22]


def test_presenter_gain_changes_only_speech_and_uses_the_original_take(quick):
    add(quick, "a", "سفر", "Moein")
    quick.settings.update({"radio_opening": True, "radio_story_chance": 100,
                           "radio_station_music": True, "radio_presenter_db": 0})
    voice = Voice()
    presenter = radio.Presenter(quick, voice)
    presenter.tick()
    old = radio.manifest(quick)
    before = old["songs"]["a"]
    audio, rate = sf.read(quick.radio_dir / before["next"])
    voice.said.clear()
    quick.settings.update({"radio_presenter_db": 2.5})
    assert radio.manifest(quick) == old  # live while the new mix is prepared
    presenter.tick()
    new = radio.manifest(quick)
    after = new["songs"]["a"]
    assert new["chime"] == old["chime"] and new["beds"] == old["beds"]
    assert new["langs"]["fa"]["opening"] == old["langs"]["fa"]["opening"]
    assert [x["source"] for x in before["stories"]] == [x["source"] for x in after["stories"]]
    assert before["stories"][0]["clip"] != after["stories"][0]["clip"]
    assert before["next"] != after["next"]
    changed, hz = sf.read(quick.radio_dir / after["next"])
    assert hz == rate and changed.shape == audio.shape
    assert 20 * np.log10(np.std(changed) / np.std(audio)) == pytest.approx(2.5, abs=.15)
    quick.settings.update({"radio_presenter_db": -2})
    presenter.tick()
    softer, _ = sf.read(quick.radio_dir / radio.manifest(quick)["songs"]["a"]["next"])
    assert 20 * np.log10(np.std(softer) / np.std(audio)) == pytest.approx(-2, abs=.15)
    assert voice.said == []  # no re-synthesis and no gain applied twice


def test_presenter_gain_keeps_quiet_syllables_linear_and_limits_only_peaks():
    samples = np.array([-.99, -.08, 0, .12, .99], dtype=np.float32)
    assert np.array_equal(radio.presenter_gain(samples, 0, 78), samples)
    raised = radio.presenter_gain(samples, 2.5, 78)
    assert np.allclose(raised[1:-1], samples[1:-1] * 10 ** (2.5 / 20))
    assert .7 < raised[-1] <= .78 and raised[-1] == -raised[0]


def test_studio_mix_preserves_time_and_level_while_cleaning_quiet_frames(service):
    mix = radio.presenter_mix(service.settings)
    rate = 24000
    t = np.arange(rate + 17) / rate
    sound = np.random.default_rng(20).normal(scale=.003, size=len(t))
    speech = (t > .1) & (t < .5)
    for hz, level in [(260, .28), (3100, .03)]:
        sound[speech] += level * np.sin(t[speech] * 2 * np.pi * hz)
    soft = (t > .61) & (t < .72)
    sound[soft] += .04 * np.sin(t[soft] * 2 * np.pi * 6500)
    original = sound.copy()
    result = radio.polish(sound, rate, mix)
    assert np.array_equal(sound, original)
    assert result.shape == sound.shape
    assert np.mean(result ** 2) == pytest.approx(np.mean(sound ** 2))
    assert np.std(result[t < .07]) < .8 * np.std(sound[t < .07])
    assert np.std(result[soft]) > .95 * np.std(sound[soft])
    assert np.std(result[soft]) < 1.25 * np.std(sound[soft])
    band = np.sin(2 * np.pi * t[speech] * 3100)
    assert result[speech] @ band > 1.25 * (sound[speech] @ band)
    assert np.array_equal(radio.polish(sound, rate, mix._replace(noise=0, presence=0)), sound)
    for short in (np.zeros(31), np.array([.5]), np.zeros(0)):
        assert np.allclose(radio.polish(short, rate, mix), short)


def test_studio_switch_upgrades_an_existing_library_once_from_the_dry_source(quick):
    quick.settings.update({"radio_opening": True, "radio_noise_db": 0,
                           "radio_presence_db": 0, "radio_voice_kbps": "64",
                           "radio_dorna_echo": 0})
    voice = Voice()
    presenter = radio.Presenter(quick, voice)
    presenter.tick()
    (quick.radio_dir / "presenter.json").write_text("[2.5, 78]")
    old = radio.manifest(quick)
    masters = {f: f.read_bytes() for f in (quick.radio_dir / "takes").glob("*.flac")}
    voice.said.clear()
    quick.settings.update({"radio_presence_db": 2.5, "radio_noise_db": 8,
                           "radio_voice_kbps": "128", "radio_music_level": 16})
    assert radio.manifest(quick) == old
    assert presenter.tick() > 0 and presenter.tick() == 0
    new = radio.manifest(quick)
    for lang, old_clips in old["langs"].items():
        clips = new["langs"][lang]
        assert clips["opening"] != old_clips["opening"]
        name, before = clips["ident"][0], old_clips["ident"][0]
        assert name != before
        info = sf.info(quick.radio_dir / name)
        assert (quick.radio_dir / name).stat().st_size * 8 / info.duration >= 128000
    assert voice.said == [] and all(f.read_bytes() == data for f, data in masters.items())
    quick.settings.update({"radio_voice_kbps": "160"})
    assert radio.plan(quick).langs["fa"]["ident"] != new["langs"]["fa"]["ident"]


def test_encoded_voice_peaks_are_checked_before_publication(tmp_path, monkeypatch):
    from karaoke import media

    out = tmp_path / "voice.mp3"
    rates = []

    def overshoot(wav, encoded, bitrate, channels):
        assert not out.exists() and channels == 1
        rates.append(bitrate)
        samples, rate = sf.read(wav)
        # Simulate a transient that still overshoots at the higher bitrate.
        samples[1] *= 1.5 if bitrate == radio.LEGACY_KBPS else 1.4
        sf.write(encoded, samples, rate, format="WAV")

    monkeypatch.setattr(media, "transcode", overshoot)
    radio.save(np.array([.1, .6, -.2]), 24000, out, peak=78)
    samples, _ = sf.read(out)
    assert rates[0] < rates[1] == rates[2]
    assert .77 < samples[1] <= .78
    assert samples[2] == pytest.approx(-2 * samples[0], abs=.0001)
    assert list(tmp_path.iterdir()) == [out]


def test_existing_recordings_upgrade_together_without_a_new_performance(quick):
    quick.settings.update({"radio_presenter_db": 0, "radio_noise_db": 0,
                           "radio_presence_db": 0, "radio_voice_kbps": "64",
                           "radio_dorna_echo": 0})
    presenter = radio.Presenter(quick, Voice())
    presenter.tick()
    old = radio.manifest(quick)
    # The original library has MP3s only. Simulate an unreadable take mid-upgrade.
    shutil.rmtree(quick.radio_dir / "takes")
    damaged = quick.radio_dir / old["langs"]["en"]["time"]["1:00"]
    original = damaged.read_bytes()
    damaged.write_bytes(b"damaged")
    quick.settings.update({"radio_presenter_db": 2.5})
    voice = Voice()
    presenter = radio.Presenter(quick, voice)
    presenter.tick()
    assert presenter.status["state"] == "error"
    assert radio.manifest(quick) == old
    assert not (quick.radio_dir / "presenter.json").exists()
    damaged.write_bytes(original)
    presenter.tick()
    assert presenter.status["state"] == "ready"
    assert radio.active_mix(quick) == radio.presenter_mix(quick.settings)
    assert radio.active_mix(quick)[:2] == (2.5, 78)
    assert not damaged.exists() and voice.said == []
    assert radio.manifest(quick)["langs"]["en"] != old["langs"]["en"]


def test_news_wins_at_song_end_and_listener_notes_are_not_repeated():
    assert js("""
      const station = {contact:{every:3},segments:[
        {what:"listener",id:8,start:20,end:800,clip:"1111111111111111.mp3"},
        {what:"news",id:1,start:100,end:200,clip:"2222222222222222.mp3"}]};
      const due = (...args) => radio.dueSegment(station,...args);
      const ordinary = [{what:"story"},{what:"next"}];
      return [due(0,[],99),due(2,[],99,1)?.what,due(2,[],100)?.what,
        due(2,["news1"],100)?.what,due(1,[],200),due(2,["listener8"],200),due(2,[],800),
        radio.insertSegment(ordinary,due(2,[],100)).map(x=>x.what),
        radio.insertSegment(ordinary,null).map(x=>x.what)];
    """) == [None, "news", "news", "listener", None, None, None,
             ["news", "next"], ["story", "next"]]


def test_precache_transfers_two_streams_and_aborts_changed_queue():
    assert js("""
      const events = [];
      const ahead = new radio.RadioAhead((url, name) => ({
        url, finished:Promise.resolve(), stop:{abort:()=>events.push(name)}}));
      const urls = {instrumental:"i", vocals:"v"};
      const prepare = id => ahead.prepare(id,urls, async () => ({from:17}), e=>{throw e});
      prepare("next");
      prepare("next");
      const pair = ahead.pending.tracks;
      await Promise.resolve();
      const selected = ahead.take("next");
      const spent = ahead.take("next");
      prepare("old"); prepare("new");
      ahead.take("changed");
      const cold = new radio.RadioAhead(()=>({
        finished:Promise.reject(Error("offline")),stop:{abort(){}}}));
      const warnings = [];
      cold.prepare("unavailable",urls,async()=>null,e=>warnings.push(e.message));
      await Promise.resolve();
      return [selected.tracks===pair,selected.head.from,spent,events,warnings,
              cold.take("unavailable")];
    """) == [True, 17, None, ["instrumental", "vocals"] * 2, ["offline"], None]


def test_break_downloads_voice_and_song_together_without_waiting_for_weather():
    app = (STATIC / "app.js").read_text("utf-8")
    plan = app[app.index("  function warmNext("):app.index("  function stopTalk()")]
    assert js("""
      const {RadioAhead, weatherDue, breakClips, stationBed, radioSlot, dueSegment} = radio;
      const id="a", alive=true, handingOff=false, radioOn=()=>true, showContact=()=>{};
      const cfg={...radio.DEFAULTS,radio_weather_every:1,
                 radio_skip_intro:true,skip_intro_seconds:17};
      const sessionGet=k=>k==="radio"?"1":null, segmentHistory=()=>[];
      const latestLibrary=async()=>({on:true,beds:["bed"],songs:{a:{out:"out",lang:"fa"},
          b:{next:"intro",lang:"fa"}},langs:{fa:{}},messages:[]});
      const tuneRadio=async()=>{};
      const songAfter=async()=>({id:"b",lyrics:{data:{lines:[]}},offset_ms:0});
      const calls=[], api=path=>{calls.push(path);return new Promise(()=>{});};
      const stemUrls=()=>({instrumental:"music",vocals:"singer"});
      const introSkip=()=>17;
      const radioAhead=new RadioAhead(url=>{calls.push(url);return {head:Promise.resolve(),
           finished:new Promise(()=>{}),stop:{abort(){}}}});
      const player={playing:true,duration:180,time:90,decodeStart:async(t,from)=>({from})};
      const loadClip=async name=>{calls.push(name);return {duration:1}};
      """ + plan + """
      const p=planBreak();
      const ready=await Promise.race([p.ready.then(()=>true),
                                      new Promise(r=>setImmediate(()=>r(false)))]);
      return [ready,calls.sort(),p.sounds.map(x=>x.what),p.theme.duration,
              radioAhead.take("b").head.from];
    """) == [True, ["/api/radio/weather", "bed", "intro", "music", "out", "singer"],
             ["out", "next"], 1, 17]


def test_prepared_tv_song_reuses_the_decoded_first_piece_without_refetch():
    app = (STATIC / "app.js").read_text("utf-8")
    stem = app[app.index("class StemPlayer {"):app.index("// A song's MP3 file")]
    tv = app[app.index("const STEM_RATE ="):app.index("\n}\n", app.index("class TvStemPlayer")) + 3]
    assert js("const MP3_FRAME = 1152;\n" + stem + tv + """
      const player = Object.create(TvStemPlayer.prototype);
      player.pieces = new Map();
      const startsEarly = async () => {}, START_EARLY_MARGIN = 1;
      const t = {rate:44100, samples:44100*100, got:50, total:100, head:Promise.resolve()};
      const prepared = {tracks:{instrumental:{...t},vocals:{...t}},
                        head:{piece:1,buffers:{instrumental:"ready",vocals:"ready"}}};
      const progress=[];
      await player.load({instrumental:"a",vocals:"b"}, (...x)=>progress.push(x), 17, prepared);
      prepared.tracks.instrumental.progress(90,100);
      return [(await player.piece(1)).vocals, player.tracks.vocals===prepared.tracks.vocals,
              progress];
      """) == ["ready", True, [["instrumental", 50, 100], ["vocals", 50, 100],
                               ["instrumental", 90, 100]]]


def test_presenter_knows_which_side_of_the_hour_it_is(service):
    fa = radio.general("fa", service.settings)["time"]
    en = radio.general("en", service.settings)["time"]
    assert fa["2:02"] == "چند دقیقه از ساعت دو گذشته."
    assert fa["2:58"] == "چند دقیقه مونده به ساعت سه."
    assert fa["11:59"] == "چند دقیقه مونده به ساعت دوازده."
    assert fa["12:58"] == "چند دقیقه مونده به ساعت یک."
    assert "مونده" in fa["2:28"] and "گذشته" in fa["2:32"]
    assert "ربع" in fa["2:14"] and "نیم" in fa["2:31"]
    assert "past two" in en["2:02"] and "to three" in en["2:58"]
    assert len(set(fa.values())) < len(fa) == len(en) == 12 * 60


def test_clock_selection_uses_speaking_minute_with_legacy_compatibility():
    assert js("""
      const times = {"2:58":"before", "3:00":"three", "3:02":"after"};
      return [58,60,62].map(m => radio.timeClip(new Date(2026, 0, 1, 2, m), times));
    """) == ["2:58", "3:00", "3:02"]


def test_story_carries_time_announcement_over_the_hour():
    assert js("""
      const start = new Date(2026, 11, 21, 14, 59, 55).getTime();
      const sounds = [{what:"story", buffer:{duration:7}}, {what:"time", buffer:{duration:3}}];
      const cfg = {...radio.DEFAULTS, radio_duck_seconds:1, radio_music_gap:1};
      const when = radio.clockAt(sounds, cfg, start);
      const times = {"2:59":"before", "3:00":"three"};
      return [when - start, radio.timeClip(new Date(when), times)];
    """) == [9000, "3:00"]


def test_news_and_listener_closing_play_once_after_the_last_voice():
    results = js("""
    data.beds=["bed"];
    data.endings={bed:"final"};
    const cfg={...radio.DEFAULTS,radio_duck_seconds:1,radio_music_gap:1,radio_fade_seconds:2};
    const clips=radio.breakClips({n:1,song:"a",next:"b",radio:data,cfg});
    return ["news","listener"].map(what => {
      const selected=radio.insertSegment(clips,{what,clip:"bulletin"});
      const sounds=selected.map(({what})=>({what,buffer:{duration:
        what==="news"?90:what==="listener"?45:what==="next"?4:2}}));
      const timing=radio.talkPlan(sounds,cfg);
      return [selected.map(x=>x.clip),timing.starts,timing.duration,timing.gains.at(-1)];
    });
    """, **RADIO)
    assert results == [[["bulletin", "b-next", "final"], [1, 92, 96], 98, [98, 0]],
                       [["bulletin", "b-next", "final"], [1, 47, 51], 53, [53, 0]]]


def test_yalda_keeps_a_comma_pause_on_both_sides_of_grandmas_stories(service):
    voice = Voice()
    p = radio.Presenter(service, voice)
    text = radio.general("fa", service.settings)["occasions"]["yalda"]
    greeting = radio.Line("fa", text)
    name = radio.clip_name(greeting, service.settings)
    result, rate = p._take(greeting, name)
    assert " ".join(voice.said) == text
    assert len(voice.said) == 3 and text.count("قصه") == 1
    assert voice.said[1].endswith("مادربزرگ،")
    pause = round(rate * service.settings["radio_yalda_pause"])
    for start in (rate // 2, rate + pause):
        assert pause and not np.any(result[start:start + pause])
        assert np.any(result[start + pause:start + pause + rate // 2])
    service.settings.update({"radio_yalda_pause": .2})
    assert radio.clip_name(greeting, service.settings) != name


def test_dorna_repeats_only_the_recorded_word_and_ducks_for_following_speech(service):
    service.settings.update({"radio_dorna_echo": 100})
    ref, middle, end, hz = radio.echo_tracks()
    p = radio.Presenter(service, Voice())
    mix = radio.presenter_mix(service.settings)._replace(presence=0, noise=0)
    at = hz // 3
    dry = np.zeros(at + len(middle) + hz // 2, dtype="float32")
    dry[at:at + len(ref)] = ref
    dry[-hz // 2:] = .1
    line = radio.Line("fa", "شما به رادیو دُرنا گوش می‌دهید.")
    wet = p.finish(line, dry, hz, mix)
    assert wet.shape == (len(dry), 2)
    np.testing.assert_array_equal(wet[:at], np.repeat(dry[:at, None], 2, axis=1))
    np.testing.assert_allclose(wet[at:at + len(middle)] - dry[at:at + len(middle), None],
                               middle, atol=1e-5)
    assert not np.array_equal(wet[:, 0], wet[:, 1])
    np.testing.assert_array_equal(wet[-hz // 2:, 0], dry[-hz // 2:])
    assert np.array_equal(p.finish(line, dry, hz, mix._replace(echo=0)), dry)
    assert np.array_equal(p.finish(radio.Line("fa", "سلام."), dry, hz, mix), dry)
    final = p.finish(radio.Line("fa", "با رادیو دورنا!"), dry[:at + len(ref)], hz, mix)
    assert len(final) == at + len(end)
    np.testing.assert_allclose(final[at + len(ref):], end[len(ref):], atol=1e-5)
    assert np.max(abs(final[at + hz:])) > np.max(abs(wet[at + hz:at + len(middle)]))
    other = np.zeros_like(dry)
    assert np.array_equal(p.finish(line, other, hz, mix), other)
    assert p.echo_warning


def test_dorna_echo_uses_a_separate_take_and_reuses_it_at_other_levels(service):
    settings = service.settings
    settings.update({"radio_dorna_echo": 0})
    before = radio.plan(service)
    settings.update({"radio_dorna_echo": 100})
    after = radio.plan(service)
    settings.update({"radio_dorna_echo": 50})
    quieter = radio.plan(service)
    for key in ("ident", "opening"):
        old, new = before.langs["fa"][key][0], after.langs["fa"][key][0]
        quiet = quieter.langs["fa"][key][0]
        assert old != new and before.takes[old] != after.takes[new]
        assert quiet != new and quieter.takes[quiet] == after.takes[new]
    assert before.langs["fa"]["time"] == after.langs["fa"]["time"]
    assert before.langs["en"] == after.langs["en"]


def test_same_recording_has_one_radio_place_without_removing_library_copies(quick):
    from karaoke.visuals import HEADER, MAGIC

    rng = np.random.default_rng(123)
    audio = rng.integers(2, 250, size=(2, 600, 4), dtype=np.uint8)
    for sid, title, who, levels in (
        ("a", "ترمه و اطلس", None, audio),
        ("b", "Termeh va Atlas", "Moein", audio + 1),
        ("c", "ترمه و اطلس", "Moein", audio[:, ::-1]),
    ):
        add(quick, sid, title, who)
        folder = quick.song_dir(sid)
        folder.mkdir(exist_ok=True, parents=True)
        (folder / "levels.bin").write_bytes(HEADER.pack(MAGIC, 10, 4, 600) + levels.tobytes())
    moods = {k: {"e": 1, "r": 2, "t": 3} for k in "abc"}
    m = radio.manifest(quick, moods=moods)
    assert all(set(slot["ids"]) == {"b", "c"} for slot in m["schedule"])
    assert m["schedule"][0]["copies"] == {"a": "b"}
    quick.settings.update({"radio_duplicate_min_seconds": 61})
    ungrouped = radio.manifest(quick, moods=moods)
    assert {sid for slot in ungrouped["schedule"] for sid in slot["ids"]} == set("abc")
    assert set("abc") <= set(m["songs"])
    assert set("abc") <= {row["id"] for row in quick.db.songs()}
    subset = radio.manifest(quick, {"a", "c"}, moods={k: moods[k] for k in "ac"})
    assert set(subset["schedule"][0]["ids"]) == {"a", "c"}
    assert js("""
      const slot = data.slot;
      const library = ["a","b","c"].map(id=>({id}));
      return [radio.radioPool(slot,library), radio.radioPool(slot,[library[0]])]
          .map(list => list.map(s=>s.id).sort());
    """, slot=m["schedule"][0]) == [["b", "c"], ["a"]]


def test_radio_defers_recent_recordings_even_on_a_slot_change_or_filtered_restart():
    app = (STATIC / "app.js").read_text("utf-8")
    mix = app[app.index("let mixing ="):app.index("function startMix(")]
    result = js("""
      const {radioPool, radioSlot} = radio;
      const {djQueue, shuffleQueue} = await import(data.home);
      const TV = false, PHONE_APP = true, activePlayer = null, recentIds = () => ["other","b"];
      const values = {dj_variety: 2, dj_artist_gap: 1};
      const getSettings = async () => ({values}), radioOn = () => true;
      const session = {}, sessionSet = (key,value) => session[key] = value;
      const sessionGet = key => session[key] ?? null;
      let orderRevision = 0, order;
      const saveOrder = ids => {order = ids; orderRevision++;};
      const startMix = songs => saveOrder(songs.map(s => s.id));
      const songs = ["other","a","b","c","d"].map(id=>({id,status:"ready"}));
      const moods = Object.fromEntries(songs.map(({id}) =>
        [id,{e:50,t:90,r:50,p:50,h:50,b:50,v:50}]));
      const slot = {hour:0,part:"morning",ids:["a","b","c","d"],copies:{other:"a"},
        repeatGap:2,heard:["b","other"]};
      const station = {schedule:[slot]};
      const api = async path => path === "/api/radio" ? station : {songs,moods};
      const report = e => {throw e;};
      """ + mix + """
      await playMix("radio", songs, songs);
      const first = [order.slice(0,2).sort(), order.slice(2)];
      slot.part = "noon";
      await tuneRadio("other",station,values);
      const next = [order[0],order.slice(1,3).sort(),order.slice(3)];
      const toast = () => {};
      const fallback = scheduledSongs({...slot,ids:["x"]}, songs);
      return [first,next,fallback.map(x=>x.id).sort()];
    """, home=(STATIC / "home.js").as_uri())
    assert result == [[["c", "d"], ["b", "a"]], ["other", ["c", "d"], ["b"]], list("abcd")]


def test_radio_gives_every_song_the_same_chance_whatever_its_mood():
    app = (STATIC / "app.js").read_text("utf-8")
    code = app[app.index("function recordingId("):app.index("function radioMembers(")]
    result = js("""
      const {djQueue, shuffleQueue} = await import(data.home);
      """ + code + """
      const song = (id, artist = "Artist " + id) => ({id, artist});
      const slot = {ids:["a","b","c"], copies:{copy:"x"}, repeatGap:1, heard:["a","x","e"]};
      const pool = ["a","b","c","copy","d","e","new"].map(id => song(id));
      const orders = Array.from({length:20}, () =>
        stationQueue(slot, null, pool, {recent:["c","b"], artistGap:1}).map(s => s.id));
      const even = {ids: Array.from({length:12}, (_, i) => "s" + i)};
      const songs = even.ids.map((id, i) => song(id, "Artist " + i % 6)), first = {};
      let close = 0;
      for (let i = 0; i < 6000; i++) {
        const queue = stationQueue(even, null, songs, {recent:[], artistGap:3});
        first[queue[0].id] = (first[queue[0].id] || 0) + 1;
        close += queue.slice(1, 4).some(s => s.artist === queue[0].artist);
      }
      return {orders, first: Object.values(first), close};
    """, home=(STATIC / "home.js").as_uri())
    for order in result["orders"]:
        # This period's song, other periods' (a new one too), then the longest ago.
        assert order[0] == "b" and set(order[1:3]) == {"d", "new"}
        assert order[3:] == ["e", "copy", "a", "c"]
    assert len(result["first"]) == 12 and all(400 < n < 600 for n in result["first"])
    assert result["close"] == 0


def test_radio_shares_what_every_device_played_until_most_songs_had_a_turn(quick):
    for sid in "abcdefghij":
        add(quick, sid, "Song " + sid, "Artist")
    for at, (sid, device) in enumerate((("a", "web"), ("b", "car"), ("c", "tv"), ("a", "phone"))):
        quick.db.add_play(sid, device, at)
    quick.settings.update({"radio_rotation_percent": 80})
    assert radio.heard(quick, set("abcdefghij"), {}) == ["a", "c", "b"]
    assert radio.heard(quick, set("bcdefghij"), {}) == ["c", "b"]
    # Copies of one recording take one turn.
    assert radio.heard(quick, set("abcdefghij"), {"a": "c"}) == ["c", "b"]
    quick.settings.update({"radio_rotation_percent": 20})
    assert radio.heard(quick, set("abcdefghij"), {}) == ["a", "c"]
    quick.settings.update({"radio_rotation_percent": 0})
    assert radio.heard(quick, set("abcdefghij"), {}) == []
    quick.settings.update({"radio_rotation_percent": 80})
    station = radio.manifest(quick, moods={k: {"e": 1, "r": 2, "t": 3} for k in "abcdefghij"})
    assert {tuple(slot["heard"]) for slot in station["schedule"]} == {("a", "c", "b")}


def test_plays_reach_the_website_before_a_player_forgets_its_own(quick):
    from karaoke import web

    add(quick, "a", "Song", "Artist")
    quick.settings.update({"radio_repeat_gap": 3})
    marks = []
    for at in range(6):
        marks.append(web.library_mark(quick))
        quick.db.add_play("a", "web", at)
    assert marks[0] == marks[2] != marks[3] == marks[5]


def test_interludes_use_only_the_selected_instrumental_and_fade_both_edges(quick):
    sid = "0123456789"
    add(quick, sid, "Song", "Artist")
    path = quick.song_dir(sid)
    path.mkdir(exist_ok=True, parents=True)
    # A strong tone starts two seconds in. No vocal file should be required.
    tone = .2 * np.sin(2 * np.pi * 440 * np.arange(24000 * 6) / 24000)
    sf.write(path / "instrumental.mp3", np.r_[np.zeros(48000), tone], 24000, format="WAV")
    with pytest.raises(SettingsValidationError):
        quick.settings.update({"radio_interludes": "../bad -1"})
    quick.settings.update({"radio_station_music": True, "radio_interludes": sid + " 2",
                           "radio_interlude_seconds": 6, "radio_interlude_every": 4})
    radio.Presenter(quick, Voice()).tick()
    manifest = radio.manifest(quick)
    (clip,) = manifest["interludes"]
    assert clip["song"] == sid and manifest["interludeEvery"] == 4
    signal, rate = sf.read(quick.radio_dir / clip["clip"])
    assert len(signal) / rate == pytest.approx(6, abs=.05)
    assert np.std(signal[rate:2*rate]) > .05
    assert max(np.std(signal[:rate//20]), np.std(signal[-rate//20:])) < .02
    assert clip["clip"] in set(radio.named(manifest))
    quick.db.delete_song(sid)
    assert not radio.manifest(quick)["interludes"]


def test_instrumental_turns_alternate_and_keep_the_bed_out_of_the_excerpt():
    station = RADIO | {"interludeEvery": 4, "interludes": [
        {"song": "x", "clip": "i1"}, {"song": "y", "clip": "i2"}]}
    assert said(3, radio=station)[0] == "i1"
    assert said(7, radio=station)[-1] == "i2"
    assert "i1" not in said(3, song="x", radio=station)
    assert "i1" not in said(3, next="x", radio=station)
    assert "i1" not in said(2, radio=station)
    result = js("""
const sound = what => ({what, buffer: {duration: 3}});
const plan = words => radio.talkPlan(words.map(sound), radio.DEFAULTS);
const a = plan(["next", "closing"]);
const b = plan(["interlude", "next", "closing"]);
const c = plan(["next", "closing", "interlude"]);
return [b.starts[0], b.bedAt, b.starts[1] - a.starts[0], c.starts[2] - a.duration,
        c.duration - a.duration, c.bedEnd - a.duration];
""")
    assert result == pytest.approx([0, 3, 3, 0, 3, 0])


def test_recorded_duets_only_publish_approved_mixes(quick):
    master = quick.radio_dir / "duets"
    master.mkdir(parents=True)
    audio = (radio.MUSIC / "opening.mp3").read_bytes()
    name = hashlib.sha256(audio).hexdigest()[:16] + ".mp3"
    (master / name).write_bytes(audio)
    with pytest.raises(SettingsValidationError):
        quick.settings.update({"radio_recorded_duets": "../bad.mp3"})
    quick.settings.update({"radio_dialogue_every": 5, "radio_recorded_duets": name})
    p = radio.plan(quick)
    assert p.langs["fa"]["duets"] == [name] and "dialogues" not in p.langs["fa"]
    assert "duets" not in p.langs["en"]
    assert not radio.manifest(quick)["langs"]["fa"]["duets"]
    speaker = radio.Presenter(quick, voice=Voice())
    speaker.make(name, p.clips[name], None, radio.presenter_mix(quick.settings))
    assert (quick.radio_dir / name).read_bytes() == audio
    assert radio.manifest(quick)["langs"]["fa"]["duets"] == [name]
    (master / name).write_bytes(b"changed")
    with pytest.raises(radio.VoiceError):
        speaker.make(name, None, None, radio.presenter_mix(quick.settings))
    assert (quick.radio_dir / name).read_bytes() == audio
    quick.settings.update({"radio_dialogue_every": 0})
    assert name not in radio.plan(quick).clips


def test_premixed_duet_is_the_whole_break_and_yields_to_news():
    assert js("""
    const cfg = {...radio.DEFAULTS, radio_dialogue_every: 5};
    data.langs.fa.duets = ["guess", "cassette"];
    data.langs.fa.occasions = {yalda:"yalda"};
    data.beds = ["bed"];
    data.endings = {bed:"end"};
    data.days = {"2026-12-21": ["yalda"]};
    const pick = (heard=[], song="a", day="2026-12-20", n=4) => radio.breakClips({
      n, song, next:"b", radio:data, cfg, now:new Date(day + "T12:00:00"), heard, random:()=>0});
    const duet = pick();
    const plan = radio.talkPlan([{...duet[0],buffer:{duration:22}}], cfg);
    return [duet, pick(["guess"])[0].clip, pick(["guess","cassette"])[0].clip,
            pick([], "b")[0].clip, pick([], "a", "2026-12-21")[0].clip,
            pick([], "a", "2026-12-20", 1)[0].clip,
            plan.starts, plan.gains, plan.duration, radio.insertSegment(duet, {what:"news"})];
    """, **RADIO) == [[{"what": "duet", "clip": "guess"}], "cassette", "a-out",
                      "b-out", "yalda", "a-out", [0], [], 22, [{"what": "news"}]]


def test_birthday_dedications_follow_metadata_and_current_lyrics(quick):
    add(quick, "11", "HappyBirthdays Bozorgsal ~ UpMusic", "")
    add(quick, "12", "Tavalodet Mobarak", "Andy")
    add(quick, "13", "تولدت مبارک", "")
    add(quick, "14", "Happy Birthday", "", "en")
    add(quick, "15", "میلاد", "معین")
    add(quick, "16", "عجب حالی داری", "")
    add(quick, "17", "تولّد دوباره", "")
    add(quick, "18", "Birthday_Song", "", "en")

    def verse(wish):
        data = {"lines": [{"words": [{"text": w} for w in wish.split()]}]}
        quick.db.save_lyrics("16", data, "file", None, None, None)

    verse("تولدت مبارک تولدت مبارک")
    p = radio.plan(quick)
    fa = p.langs["fa"]["birthdays"]
    assert {s for s, v in p.songs.items() if v.get("next") == fa["any"]} == {"11", "12", "13", "16"}
    assert "دسامبر" in p.clips[fa["12"]].text and "ژانویه" in p.clips[fa["1"]].text
    assert "December" in p.clips[p.langs["en"]["birthdays"]["12"]].text
    assert p.songs["14"]["next"] == p.songs["18"]["next"] == p.langs["en"]["birthdays"]["any"]
    verse("فقط یک بار تولدت مبارک")
    assert radio.plan(quick).songs["16"].get("next") != fa["any"]
    quick.settings.update({"radio_birthdays": False})
    assert "birthdays" not in radio.plan(quick).langs["fa"]


def test_birthday_survives_news_and_duet_and_uses_upcoming_language():
    assert js("""
      data.langs.en.birthdays = {any:"wish", 12:"dec", 1:"jan"};
      data.songs.b.next = "wish";
      data.langs.fa.duets = ["full-duet"];
      const play = month => radio.breakClips({radio:data,n:1,song:"a",next:"b",
        now:new Date(2026,month-1,1),cfg:{radio_dialogue_every:1}});
      return [radio.openingClip(data, "b", 10, 12),
        ...radio.insertSegment(play(12), {clip:"news"}).map(s=>s.clip),
        ...play(1).map(s=>s.clip), ...play(5).map(s=>s.clip)];
    """, **RADIO) == ["dec", "news", "dec", "a-out", "jan", "a-out", "wish"]


def test_fahrenheit_forecast_matches_unit_and_keeps_other_regions(service):
    fa = radio.general("fa", service.settings)["fahrenheit"]
    assert "صد و چهار درجهٔ فارنهایت" in fa["104"]
    assert fa["74"] == "دمای هوا حدود هفتاد و چهار درجهٔ فارنهایت است."
    spoken = radio.general("en", service.settings)["fahrenheit"]
    assert "minus three degrees Fahrenheit" in spoken["-3"]
    assert js("""
      data.langs.fa.fahrenheit = {"-3":"fahrenheit"};
      return ["fahrenheit", "celsius"].map(unit => radio.breakClips({
        radio:data,n:1,song:"a",next:"b",cfg:{radio_weather_every:1},
        weather:{sky:"rain", temp:-3, unit}}).filter(c=>c.what==="weather").map(c=>c.clip));
    """, **RADIO) == [["fa-rain", "fahrenheit"], ["fa-rain", "fa-cold"]]


def test_recitals_are_bound_to_current_lyrics_and_reviewed_before_air(quick, monkeypatch):
    from karaoke import news_quality

    sid = "0123456789"
    add(quick, sid, "پرواز", "Ebi")
    add(quick, "abcdef0123", "پرواز", "Ebi")

    def lyrics(text):
        line = {"words": [{"text": t} for t in text.split()]}
        quick.db.save_lyrics(sid, {"lines": [line]}, "human", None, None, None)

    lyrics("یک روز پرنده ها پر می‌کشند")
    verse = "یک روز، پرنده‌ها پر می‌کشند."
    quick.settings.update({"radio_story_chance": 50, "radio_recitals": f"{sid} = {verse}"})
    seen = []

    class Reviewer:
        def __init__(self, presenter, detail):
            self.listener = self
            self.revision = "v1"

        def take(self, text):
            seen.append(text)
            return np.zeros(24000), 24000

        def finish(self):
            seen.append("checked")

        def close(self):
            seen.append("closed")

    monkeypatch.setattr(news_quality, "Reviewer", Reviewer)
    voice = Voice()
    presenter = radio.Presenter(quick, voice)
    presenter.revision = lambda _: ("v1", "test")

    def recitals():
        return [(key, item["clip"]) for key, song in radio.manifest(quick)["songs"].items()
                for item in song.get("stories", []) if item.get("kind") == "recital"]

    assert not recitals()
    presenter.tick()
    (key, name), = recitals()
    assert key == sid and seen[0].startswith(verse) and "ابی" in seen[0]
    assert seen[1:] == ["checked", "closed"] and seen[0] not in voice.said
    assert name in set(radio.named(radio.manifest(quick, {sid})))
    assert name not in set(radio.named(radio.manifest(quick, {"abcdef0123"})))
    assert not radio.manifest(quick)["interludes"]
    assert any(item.get("source") for item in radio.manifest(quick)["songs"][sid]["stories"])
    presenter.tick()
    assert len(seen) == 3
    quick.settings.update({"radio_story_chance": 0})
    assert not recitals()
    quick.settings.update({"radio_story_chance": 50})
    lyrics("دیگر خبری از پرنده‌ها نیست")
    assert not recitals()
    presenter.tick()
    assert presenter.status["error"] and sid in presenter.status["error"]
    assert not (quick.radio_dir / name).exists()
    lyrics("یک روز پرنده ها پر می‌کشند")
    monkeypatch.setattr(Reviewer, "take", lambda self, text: None)
    presenter.tick()
    assert not recitals() and presenter.status["error"]
    assert radio.manifest(quick)["songs"][sid]["out"]
    assert seen[-1] == "closed"


@pytest.mark.parametrize("row", [
    "wrong = سلام.", "0123456789 = ", "0123456789 = abc",
    "0123456789 = صبح.\n0123456789 = شب.",
])
def test_invalid_recital_settings_are_rejected(service, row):
    with pytest.raises(SettingsValidationError, match="song ID"):
        service.settings.update({"radio_recitals": row})


def test_recital_plays_after_matching_song_in_place_of_recap_and_only_once():
    result = js("""
      const station = data.station;
      station.songs.a.stories = [{clip:"verse", kind:"recital"}, {clip:"fact"}];
      const play = (song, next, heard, random) => radio.breakClips({
        n:0, opened:true, song, next, radio:station, heard, random:()=>random,
        cfg:{...radio.DEFAULTS, radio_story_chance:50}
      }).map(c => c.clip);
      return [play("a","b",[],0), play("a","b",["verse"],0),
              play("a","b",[],0.9), play("b","a",[],0)];
    """, station=RADIO)
    assert result == [["verse", "b-next"], ["fact", "b-next"],
                      ["a-out", "b-next"], ["b-out", "a-next"]]


@pytest.mark.parametrize("status,kind,synthesis", [
    (500, "synthesis_failed", True),
    (500, "pronunciations_invalid", False),
    (503, "synthesis_failed", False),
])
def test_only_render_failures_allow_rephrasing(service, monkeypatch, status, kind, synthesis):
    import io
    import json
    import urllib.error
    import urllib.request

    def respond(req, **kwargs):
        data = json.dumps({"error": {"kind": kind, "message": "Cannot speak"}}).encode()
        raise urllib.error.HTTPError(req.full_url, status, "error", {}, io.BytesIO(data))

    monkeypatch.setattr(urllib.request, "urlopen", respond)
    with pytest.raises(radio.VoiceError) as exc:
        radio.speak(radio.Line("fa", "خبرهای ساعت دو"), service.settings)
    assert isinstance(exc.value, radio.SynthesisFailed) is synthesis
