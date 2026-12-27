"""The studio accepts verified facts and owner-approved audio, never raw submissions."""

import io
import json
from datetime import datetime, timedelta

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from karaoke import bulletins as b
from karaoke import georgia as g
from karaoke import listeners, radio, server
from karaoke.config import SettingsValidationError
from karaoke.service import ServiceError


def timestamp(iso):
    return int(datetime.fromisoformat(iso).replace(tzinfo=g.ATL).timestamp())


def test_schedule_is_atlanta_local_even_at_the_dst_change(service):
    s = service.settings
    assert s["radio_news_times"] == "hourly"
    assert next(b.schedule(s, timestamp("2026-03-08T01:55")))[0] == timestamp("2026-03-08T03:00")
    fall = timestamp("2026-11-01T01:00")
    hours = list(b.schedule(s, fall - 1))
    assert [start for start, _, _ in hours[:3]] == [fall, fall + 3600, fall + 7200]
    assert next(b.schedule(s, timestamp("2026-12-21T23:59")))[0] == timestamp("2026-12-22T00:00")
    s.update({"radio_news_times": "07:30, 12:30, 17:30, 20:30"})
    assert next(b.schedule(s, timestamp("2026-03-08T00:15")))[0] == timestamp("2026-03-08T07:30")
    assert next(b.schedule(s, timestamp("2026-11-01T05:30")))[0] == timestamp("2026-11-01T07:30")
    for bad in ("garbage", "07:30, 07:30, 17:30, 20:30", "01:00, 02:30, 03:00, 24:00"):
        with pytest.raises(SettingsValidationError):
            s.update({"radio_news_times": bad})
    with pytest.raises(SettingsValidationError):
        s.update({"radio_news_minimum": 50, "radio_news_target": 42})


def test_calendar_uses_known_facts_only_and_skips_cancellations_and_politics():
    when = datetime(2026, 12, 21, 13, tzinfo=g.ATL)

    def event(title, date="Dec 23, 2026", details=""):
        return f"""<table class='eventTitle'><a href='/info/77?c=2' aria-label='Fort Yargo
 State Park - {title} - Wednesday, {date} 6 PM to 8 PM'>{title}</a></table>{details}""".replace(
            "\n ", " "
        )

    raw = (
        event("Full Moon Hike", "Dec 21, 2025")
        + event("Full Moon Hike", details="Cancelled")
        + event("Full Moon Hike", details="Election campaign")
        + event("Church yoga")
        + event("Full Moon Hike", details="مسجد")
        + event("Guided Hike - Traffic Advisory")
        + event("Unknown event")
        + event("Full Moon Hike", details="unverified free text")
    )
    items = list(g.events("Georgia State Parks", raw, when, 6))
    assert len(items) == 1
    assert "چهارشنبه، ساعت ششِ شب" in items[0].text and "unverified" not in items[0].text
    assert items[0].url == "https://explore.gastateparks.org/info/77?c=2"
    pcc = """wpem-event-action-url <h3 class="wpem-heading-text">Poetry</h3>
              Tuesday, December 22nd, 2026 @ 07:30 PM"""
    assert next(g.events("Atlanta PCC", pcc, when, 6)).community
    assert not list(g.events("Atlanta PCC", pcc + " political", when, 6))
    assert not list(g.events("Atlanta PCC", pcc, when + timedelta(days=2), 6))


def test_uga_converts_utc_and_only_uses_local_fixtures():
    event = """BEGIN:VEVENT
DTSTART:20261221T190000Z
SUMMARY:University of Georgia Women's Basketball vs Alabama State
LOCATION:Athens\\, Ga.\\, Stegeman Coliseum
END:VEVENT
"""
    raw = "BEGIN:VCALENDAR\n" + event + event.replace("Athens", "Austin")
    items = list(g.events("UGA", raw, datetime(2026, 12, 21, 13, tzinfo=g.ATL), 6))
    assert len(items) == 1
    assert "ساعت دوِ بعدازظهر" in items[0].text and "زنان" in items[0].text


def test_arts_and_distinct_outings_lead_the_bulletin():
    now = datetime(2026, 12, 21, 13, tzinfo=g.ATL)
    gallery = r"""BEGIN:VEVENT
DTSTART:20261222T130000Z
SUMMARY:Circle Gallery Presents: Contrapunto Latin American Artists Collective
LOCATION:Jackson Street Building\, Circle Gallery
END:VEVENT
"""
    raw = "BEGIN:VCALENDAR\n" + gallery + gallery.replace("Circle Gallery", "Unknown")
    exhibit, = g.events("UGA", raw, now, 6)
    assert "نمایشگاه" in exhibit.text and "هنرمندان آمریکای لاتین" in exhibit.text
    parks = "".join(
        f"<a class='eventTitle' href='/info/77?c=2' aria-label='{venue} State Park - "
        f"{title} - Wednesday, Dec 23, 2026 6 PM to 8 PM'></a>"
        for venue, title in [
            ("Fort Yargo", "Junior Ranger Camp"),
            ("Tallulah Gorge", "Winter Jr. Ranger Camp"),
            ("Fort Yargo", "Pinecone Craft"),
        ]
    )
    camp, another_camp, craft = g.events("Georgia State Parks", parks, now, 6)
    sky = g.Story("forecast", "NWS", g.NWS, "هوا")
    pool = [sky, camp, another_camp, craft, exhibit]
    assert list(b.ordered(pool, [], 0, 0)) == [camp, exhibit, craft, sky]
    history = [{"key": camp.key, "community": False, "text": camp.text}]
    ranked = list(b.ordered(pool, history, 0, 0, repeats=True))
    assert ranked == [another_camp, exhibit, craft, sky]


def test_different_hikes_leave_space_for_other_kinds_of_outings():
    now = datetime(2026, 12, 21, 13, tzinfo=g.ATL)
    raw = "".join(
        f"<a class='eventTitle' href='/info/77?c=2' aria-label='Fort Yargo State Park - "
        f"{title} - Wednesday, Dec 23, 2026 6 PM to 8 PM'></a>"
        for title in ["Full Moon Hike", "Waterfall Hike", "Campfire Songs and Sing-alongs"]
    )
    moon, falls, songs = g.events("Georgia State Parks", raw, now, 6)
    pool = [moon, falls, songs]
    assert list(b.ordered(pool, [], 0, 0)) == [moon, songs]
    history = [{"key": moon.key, "community": False, "text": moon.text}]
    assert list(b.ordered(pool, history, 0, 0, repeats=True)) == [falls, songs]


def test_weather_must_cover_the_entire_air_window():
    at = datetime(2026, 12, 21, 7, 30, tzinfo=g.ATL)
    end = at + timedelta(minutes=30)
    nws = json.dumps(
        {
            "properties": {
                "updateTime": at.isoformat(),
                "periods": [
                    {
                        "startTime": at.isoformat(),
                        "endTime": end.isoformat(),
                        "temperature": 59,
                        "temperatureUnit": "F",
                        "isDaytime": True,
                        "probabilityOfPrecipitation": {"value": 20},
                    }
                ],
            }
        }
    )
    line = next(g.weather(nws, at, end, 1))
    assert "پنجاه و نه درجهٔ فارنهایت" in line.text and "بیست درصد" in line.text
    for temp, spoken in [(104, "صد و چهار"), (-3, "منفی سه"), (0, "صفر")]:
        data = json.loads(nws)
        data["properties"]["periods"][0]["temperature"] = temp
        assert spoken + " درجهٔ فارنهایت" in next(g.weather(json.dumps(data), at, end, 1)).text
    assert not list(g.weather(nws.replace('"F"', '"C"'), at, end, 1))
    assert not list(g.weather(nws, at, end + timedelta(seconds=1), 1))
    with pytest.raises(ValueError):
        list(g.weather(nws, at + timedelta(hours=2), end, 1))


def test_failed_source_does_not_let_arbitrary_headlines_through(service, caplog):
    def get(url):
        if url == g.GPB:
            return '<a href="/news/2026/12/20/presidential-campaign">politics</a>'
        raise OSError("Private access details")

    at = datetime(2026, 12, 21, 12, tzinfo=g.ATL)
    items, failed = g.collect(service.settings, at, at, at + timedelta(minutes=30), 1, get)
    assert not items and "UGA" in failed and "GPB" not in failed
    assert all(r.fallback for r in caplog.records) and "Private" not in caplog.text


def test_community_rotation_and_previous_headlines():
    local = g.Story("1", "parks", g.PARKS, "گردش")
    culture = g.Story("2", "PCC", g.PCC, "شعر", True)
    pool = [local, culture]
    assert list(b.ordered(pool, [], 20, 3)) == [local]
    past = [{"key": str(i), "community": False} for i in range(3, 7)]
    assert list(b.ordered(pool, past, 20, 3)) == [culture, local]
    assert list(b.ordered(pool, past + [{"key": "2", "community": True}], 20, 3)) == [local]


def recording(seconds=1, fmt="WAV"):
    out = io.BytesIO()
    raw = np.sin(np.arange(seconds * listeners.RATE) * 0.1) * 0.15
    sf.write(out, raw, listeners.RATE, format=fmt, subtype="OPUS" if fmt == "OGG" else "PCM_16")
    return out.getvalue()


def presenter(service, monkeypatch):
    monkeypatch.setattr(radio, "save",
                        lambda sound, rate, out, peak, kbps, trim_db: out.write_bytes(b"complete"))
    service.radio_dir.mkdir(exist_ok=True)
    voice = recording(8)
    return radio.Presenter(service, lambda line, settings: voice)


def test_news_is_prepared_once_persisted_and_expires(service, monkeypatch):
    p = presenter(service, monkeypatch)
    at = timestamp("2026-12-21T12:30")
    calls = []

    def feed(*args):
        calls.append(args)
        return [g.Story(str(i), "UGA", g.UGA, "خبر") for i in range(10)], ["PCC"]

    b.tick(p, clock=lambda: at, collect=feed)
    assert not calls
    service.settings.update({"radio_news": True, "radio_news_times": "07:30, 12:30, 17:30, 20:30"})
    b.tick(p, clock=lambda: at - 3601, collect=feed)
    assert not calls
    b.tick(p, clock=lambda: at - 60, collect=feed)
    b.tick(radio.Presenter(service), clock=lambda: at, collect=feed)
    assert len(calls) == 1
    row = service.db.conn().execute("SELECT * FROM bulletins").fetchone()
    data = json.loads(row["detail"])
    assert data["skipped"] == ["PCC"] and 30 <= data["seconds"] <= 60
    assert "اخبار ساعت دوازده و نیم به وقت آتلانتا" in data["opening"]
    assert data["closing"] == "این بود خبرهای این ساعتِ جورجیا. برمی‌گردیم به موسیقی."
    segments = len(data["items"]) + 2
    assert data["seconds"] == round(8 * segments + 0.12 * (segments - 1), 1)
    (segment,) = b.available(service, at)
    assert segment["start"] == at and segment["clip"] == row["clip"]
    assert not b.available(service, at + 1800)
    service.settings.update({"radio_news": False})
    assert not b.available(service, at)


@pytest.mark.parametrize("source", ["MARTA", "GDOT"])
def test_prepared_transport_edition_is_replaced_before_playback(service, monkeypatch, source):
    p = presenter(service, monkeypatch)
    service.settings.update({"radio_news": True})
    at = timestamp("2026-12-21T12:00")
    (service.radio_dir / "old.mp3").write_bytes(b"old")
    detail = json.dumps({"items": [{"source": source}]})
    service.db.write(
        "INSERT INTO bulletins VALUES(?,?,?,?,?,?)",
        (at, at + 1800, "ready", at, "old.mp3", detail),
    )
    assert not b.available(service, at)
    news = g.Story("tour", "UGA", g.UGA, "بازدید از موزه")
    b.tick(p, clock=lambda: at, collect=lambda *args: ([news], []))
    current, = b.available(service, at)
    assert current["clip"] != "old.mp3"


def test_bulletin_clock_uses_slot_and_custom_station():
    assert b.introduction(datetime(2026, 12, 21, 17, 30, tzinfo=g.ATL), "رادیو من") == (
        "سلام. از رادیو من، اخبار ساعت پنج و نیم به وقت آتلانتا رو می‌شنوید."
    )
    assert b.introduction(datetime(2026, 12, 21, 0, 15, tzinfo=g.ATL), "رادیو من") == (
        "سلام. از رادیو من، اخبار ساعت دوازده و ربع به وقت آتلانتا رو می‌شنوید."
    )


def test_peach_story_has_context_without_fixed_chill_counts():
    at = datetime(2026, 12, 21, 12, tzinfo=g.ATL)
    raw = '<a href="/news/2026/12/20/peach-trees-are-running-behind-on-chill-hours">story</a>'
    story, = g.features("GPB", raw, at, 3)
    assert "درخت هلو" in story.text and "شکوفه" in story.text
    assert "به گزارشِ رادیوی عمومیِ جورجیا" in story.text and "درخت‌های هلو" in story.text
    assert "نود" not in story.text


def test_empty_news_does_not_play_an_old_bulletin_and_retries(service, monkeypatch):
    p = presenter(service, monkeypatch)
    service.settings.update({"radio_news": True, "radio_news_times": "07:30, 12:30, 17:30, 20:30"})
    at = timestamp("2026-12-21T12:30")
    attempts = []

    def empty(*args):
        attempts.append(True)
        return [], []

    for sec in (0, 10, 301):
        b.tick(p, clock=lambda sec=sec: at + sec, collect=empty)
    assert len(attempts) == 2
    assert not b.available(service, at)
    assert service.db.conn().execute("SELECT state FROM bulletins").fetchone()[0] == "empty"


def test_private_preview_manual_approval_then_withdrawal(service, monkeypatch):
    service.settings.update({"radio_listeners": True, "web_url": "https://karaoke.example"})
    raw = recording()
    for _ in range(2):
        listeners.ingest(service, "voice/abc", raw)
    assert not radio.segments(service)
    route = "/api/radio/inbox"
    app = server.create_app(service, start_pipeline=False)
    remote = TestClient(app, base_url="http://localhost", client=("192.168.1.3", 98))
    assert remote.get(route).status_code == 403
    assert remote.get(route + "/1").status_code == 403
    assert remote.post(route + "/1/approve", headers={"X-Radio-Studio": "1"}).status_code == 403
    owner = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 98))
    assert len(owner.get(route).json()["notes"]) == 1
    assert owner.get(route + "/1").content.startswith(b"fLaC")
    assert owner.post(route + "/1/approve").status_code == 403
    owner.headers.update({"X-Radio-Studio": "1"})
    assert owner.post(route + "/1/approve").is_success
    assert not radio.segments(service)
    listeners.prepare(presenter(service, monkeypatch))
    (segment,) = radio.segments(service)
    assert segment["what"] == "listener"
    manifest = radio.manifest(service)
    assert "voice/abc" not in str(manifest) and segment["clip"] in set(radio.named(manifest))
    assert owner.post(route + "/1/reject").is_success
    assert not radio.segments(service)
    assert owner.get(route + "/1").status_code == 404
    assert owner.post(route + "/1/approve").status_code == 404


def test_telegram_only_receives_private_voice_and_never_exposes_bot_secrets(service):
    service.settings.update({"radio_listeners": True})
    inbox = listeners.Inbox(service)
    inbox.identify("7", "ExampleBot")
    (service.root / listeners.TOKEN).write_text("7:dummy")

    class Fake:
        def call(self, method, **fields):
            assert method == "getUpdates" and fields["offset"] == 0
            return [
                {
                    "update_id": n,
                    "message": {
                        "chat": {"type": kind},
                        "from": {"is_bot": False},
                        "voice": {"duration": 1, "file_unique_id": str(n)},
                    },
                }
                for n, kind in enumerate(["group", "private"])
            ]

        def download(self, voice, limit):
            assert voice["file_unique_id"] == "1"
            return recording(fmt="OGG")

    inbox.receive(Fake(), "7", 0)
    assert service.db.conn().execute("SELECT cursor FROM radio_inbox").fetchone()[0] == 2
    assert len(inbox.info()["notes"]) == 1
    assert inbox.info()["contact"]["url"] == "https://t.me/ExampleBot?start=radio"
    assert "dummy" not in str(inbox.info()) + str(radio.manifest(service))
    assert not radio.segments(service)
    with pytest.raises(ServiceError):
        listeners.ingest(service, "invalid", b"not a voice note")

def test_hourly_editions_recheck_old_stories_and_put_updates_first(service, monkeypatch):
    p = presenter(service, monkeypatch)
    service.settings.update({"radio_news": True})
    at = timestamp("2026-12-21T14:00")
    local = g.Story("park", "Parks", g.PARKS, "گردش")
    past = g.Story("old", "UGA", g.UGA, "مسابقه")
    temp = g.Story("sky", "NWS", g.NWS, "پانزده درجه")
    changed = g.Story("sky", "NWS", g.NWS, "هفده درجه")
    fresh = g.Story("update", "GPB", g.GPB, "خبر تازه")
    calls = []

    def feed(s, now, edition, end, slot):
        calls.append(edition.hour)
        pool = [local, past, temp] if edition.hour == 14 else [local, changed, fresh, fresh]
        return pool, []

    for n in range(3):
        b.tick(p, clock=lambda n=n: at + n * 3600 - 60, collect=feed)
    assert calls == [14, 15, 16]
    rows = service.db.conn().execute("SELECT * FROM bulletins ORDER BY start").fetchall()
    assert [r["state"] for r in rows] == ["ready"] * 3
    first, second, third = [json.loads(r["detail"]) for r in rows]
    assert "اخبار ساعت دو به وقت آتلانتا" in first["opening"]
    assert "اخبار ساعت سه به وقت آتلانتا" in second["opening"]
    assert [x["key"] for x in second["items"]] == ["sky", "update", "park"]
    assert second["items"][0]["text"] == "هفده درجه"
    assert {x["key"] for x in third["items"]} == {"sky", "update", "park"}
    assert [x["start"] for x in b.available(service, at + 7200)] == [at + 7200]
    assert [x["id"] for x in b.available(service, at + 7200)] == [at + 7200]


@pytest.mark.parametrize("slot", range(4))
def test_hourly_round_checks_features_and_forecasts_without_transport(service, slot):
    at = datetime(2026, 12, 21, 3, tzinfo=g.ATL)
    urls = []

    def get(url):
        urls.append(url)
        raise OSError("offline")

    items, failed = g.collect(service.settings, at, at, at + timedelta(minutes=30), slot, get)
    assert not items and {g.NWS, g.GPB, g.UGA, g.PARKS}.issubset(urls)
    assert not ({"MARTA", "GDOT"} & set(failed))
    assert len(set(urls)) == len(urls) == len(failed)


def test_only_paired_home_phone_can_review_and_mac_can_revoke(service, monkeypatch):
    service.settings.update({"radio_listeners": True})
    listeners.ingest(service, "voice/only", recording())
    app = server.create_app(service, start_pipeline=False)
    root = "/api/radio/inbox"
    address = "http://192.168.1.10:8765"
    studio = {"X-Radio-Studio": "1"}
    mac = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 98), headers=studio)
    phone = TestClient(app, base_url=address, client=("192.168.1.3", 98), headers=studio)
    stranger = TestClient(app, base_url=address, client=("192.168.1.4", 98), headers=studio)
    assert phone.get(root + "/mobile").json() == {"paired": False, "enabled": True}
    assert phone.post(root + "/code").status_code == 403
    assert phone.get(root + "/1").status_code == 403
    code = mac.post(root + "/code").json()["code"]
    assert stranger.post(root + "/pair", json={"code": "wrong"}).status_code == 403
    assert phone.post(root + "/pair", json={"code": code}).status_code == 403
    code = mac.post(root + "/code").json()["code"]
    res = phone.post(root + "/pair", json={"code": code})
    assert res.is_success and "httponly" in res.headers["set-cookie"].lower()
    assert "samesite=strict" in res.headers["set-cookie"].lower()
    assert stranger.post(root + "/pair", json={"code": code}).status_code == 403
    assert phone.get(root + "/mobile").json()["pending"] == 1
    assert "notes" not in phone.get(root + "/mobile").json()
    assert phone.get(root).json()["notes"][0]["status"] == "pending"
    assert phone.get(root + "/1").content.startswith(b"fLaC")
    assert phone.post(root + "/connect", json={}).status_code == 403
    assert phone.post(root + "/unpair").status_code == 403
    cross = {"Sec-Fetch-Site": "cross-site"}
    assert phone.post(root + "/1/approve", headers=cross).status_code == 403
    assert phone.post(root + "/1/approve", headers={"X-Radio-Studio": "0"}).status_code == 403
    assert phone.post(root + "/1/approve").is_success
    assert phone.get(root + "/mobile").json()["pending"] == 0
    assert stranger.get(root).status_code == 403
    assert mac.post(root + "/unpair").is_success
    assert phone.get(root + "/1").status_code == 403
    assert phone.post(root + "/1/reject").status_code == 403
    assert mac.get(root).json()["notes"][0]["status"] == "approved"
    assert mac.post(root + "/1/reject").is_success


def test_mobile_session_and_code_expire_without_dropping_notes(service, monkeypatch):
    from types import SimpleNamespace

    now = 1_000
    access = listeners.ReviewAccess(service)
    monkeypatch.setattr(listeners, "time", SimpleNamespace(time=lambda: now))
    code = access.issue()
    now += service.settings["radio_listener_pair_minutes"] * 60
    with pytest.raises(ServiceError):
        access.pair(code)
    key, seconds = access.pair(access.issue())
    assert listeners.ReviewAccess(service).allows(key)
    assert not access.allows(None)
    now += seconds
    assert not access.allows(key)


def test_producer_note_is_previewable_but_cannot_go_on_air(service, monkeypatch):
    import base64

    service.settings.update({"radio_listeners": True, "web_url": "https://karaoke.example"})
    key = "voice/producer-ab12"
    audio = base64.b64encode(recording()).decode()
    removed = []

    def spool(self, method, path, body=None, headers=None):
        if (method, path) == ("GET", "/voice"):
            return {"keys": [key]}
        if (method, path) == ("GET", "/" + key):
            return {"audio": audio}
        assert (method, path) == ("POST", "/voice/delete")
        assert headers == {"Content-Type": "application/json"}
        removed.append(json.loads(body)["key"])

    monkeypatch.setattr(listeners.web.Website, "_call", spool)
    inbox = listeners.Inbox(service)
    limit = inbox.space()
    inbox.website()
    assert removed == [key] and inbox.space() == limit - 1
    (note,) = inbox.info()["notes"]
    assert note["status"] == "producer"
    review = listeners.ReviewAccess(service)
    token, _ = review.pair(review.issue())
    assert review.summary(token)["pending"] == 1
    owner = TestClient(server.create_app(service, start_pipeline=False),
                       base_url="http://127.0.0.1", client=("127.0.0.1", 98))
    owner.headers.update({"X-Radio-Studio": "1"})
    route = f"/api/radio/inbox/{note['id']}"
    assert owner.get(route).content.startswith(b"fLaC")
    denied = owner.post(route + "/approve")
    assert denied.status_code == 403 and "producer" in denied.text.lower()
    listeners.prepare(presenter(service, monkeypatch))
    assert not radio.segments(service)
    assert inbox.info()["notes"][0]["status"] == "producer"
    assert owner.post(route + "/reject").is_success
    assert owner.get(route).status_code == 404
    assert review.summary(token)["pending"] == 0 and inbox.space() == limit


def test_calendar_window_uses_atlanta_edition_date_including_midnight(service):
    start = datetime(2026, 12, 31, 23, 45, tzinfo=g.ATL)
    end = start + timedelta(minutes=30)
    dates = ["Dec 31, 2026 11:50 PM", "Jan 1, 2027 8 AM", "Jan 2, 2027 8 AM"]
    parks = "".join(
        f"<a class='eventTitle' href='/info/77?c=2' aria-label='Fort Yargo State Park - "
        f"Full Moon Hike - {day}'></a>" for day in dates
    )
    def get(url):
        if url == g.PARKS:
            return parks
        raise OSError("unused feed")

    def stories(at, until):
        return g.collect(service.settings, start, at, until, 2, get)[0]

    assert len(stories(start, end)) == 1
    assert len(stories(end, end + timedelta(minutes=30))) == 2
    service.settings.update({"radio_news_tomorrow": False})
    assert not stories(start, end)
    assert len(stories(end, end + timedelta(minutes=30))) == 1


def test_calendar_limit_survives_skipped_audio_and_replaces_cached_news(service, monkeypatch):
    p = presenter(service, monkeypatch)
    service.settings.update({"radio_news": True, "radio_news_target": 60})
    at = timestamp("2026-12-21T14:00")
    outings = [g.Story(str(i), "Georgia State Parks", g.PARKS, f"گردش {i}", activity=str(i))
               for i in range(5)]
    sky = g.Story("sky", "NWS", g.NWS, "هوا")
    news = g.Story("local", "GPB", g.GPB, "خبر")
    def run(start, pool):
        b.tick(p, clock=lambda: start, collect=lambda *args: (pool, []))
        row = service.db.conn().execute(
            "SELECT * FROM bulletins WHERE start=?", (start,)
        ).fetchone()
        assert row["state"] == "ready"
        return [i["source"] for i in json.loads(row["detail"])["items"]]

    park = outings[0].source
    assert run(at, outings) == [park, park]
    assert run(at + 3600, outings + [sky, news]) == ["NWS", "GPB", park, park]
    service.settings.update({"radio_news_events": 1})
    assert not b.available(service, at + 3600)
    assert run(at + 3600, outings + [sky]) == ["NWS", park]
    service.settings.update({"radio_news_events": 2})
    speak = b.speak
    monkeypatch.setattr(b, "speak", lambda p, t: None if t == sky.text else speak(p, t))
    assert run(at + 7200, outings + [sky]) == [park, park]
    with pytest.raises(SettingsValidationError):
        service.settings.update({"radio_news_events": 3})


def test_rebuild_cached_celsius_bulletin_only(service):
    def usable(text):
        detail = {"calendar": b.calendar_rules(service.settings),
                  "items": [{"source": "NWS", "text": text}]}
        return b.current({"state": "ready", "detail": json.dumps(detail)}, service.settings)

    assert not usable("دما پانزده درجهٔ سانتی‌گراد است.")
    assert usable("دما پنجاه و نه درجهٔ فارنهایت است.")


@pytest.mark.parametrize("hour", range(1, 13))
def test_ravi_uses_reviewed_hourly_greeting_with_the_local_station(hour):
    from karaoke import news_quality
    at = datetime(2026, 12, 21, hour, 0, tzinfo=g.ATL)
    original = b.introduction(at, "رادیو من")
    greeting = b.introduction(at, "رادیو من", voice="pokka-ravi")
    assert greeting == news_quality.variants(original)[1]
    assert news_quality.time_words(greeting) == news_quality.time_words(original)
    assert "رادیو من" in greeting
    assert b.introduction(at, "رادیو من", voice="mana-dariush") == original
