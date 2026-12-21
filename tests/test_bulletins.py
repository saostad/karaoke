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
        + event("Unknown event")
        + event("Full Moon Hike", details="unverified free text")
    )
    items = list(g.events("Georgia State Parks", raw, when, 6))
    assert len(items) == 1
    assert "چهارشنبه، ساعت شش شب" in items[0].text and "unverified" not in items[0].text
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
    assert "ساعت دو بعدازظهر" in items[0].text and "زنان" in items[0].text


def test_weather_and_roads_must_cover_the_entire_air_window():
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
    assert "پانزده" in line.text and "بیست درصد" in line.text
    assert not list(g.weather(nws, at, end + timedelta(seconds=1), 1))
    with pytest.raises(ValueError):
        list(g.weather(nws, at + timedelta(hours=2), end, 1))
    url = "https://us-datacloud.one.network/wzdxopenfeed?test"
    data = {
        "feed_info": {"update_date": at.isoformat()},
        "features": [
            {
                "properties": {
                    "core_details": {
                        "event_type": "work-zone",
                        "road_names": ["I-75"],
                        "direction": "northbound",
                        "description": "Road construction on I-75 northbound at I-285.",
                    },
                    "is_start_date_verified": True,
                    "event_status": "active",
                    "start_date": at.isoformat(),
                    "end_date": (end + timedelta(hours=1)).isoformat(),
                }
            }
        ],
    }

    def read(target):
        if target == g.ROADS:
            return json.dumps(
                [{"state": "Georgia", "active": True, "needapikey": False, "url": {"url": url}}]
            )
        assert target == url
        return json.dumps(data)

    story = next(g.traffic(read, at, end, 60))
    assert "شمال" in story.text and "?" not in story.url
    data["features"][0]["properties"]["end_date"] = end.isoformat()
    assert not list(g.traffic(read, at, end, 60))
    with pytest.raises(ValueError):
        list(g.traffic(read, at, end, 15))


def test_failed_source_does_not_let_arbitrary_headlines_through(service, caplog):
    def get(url):
        if url == g.GPB:
            return '<a href="/news/2026/12/20/presidential-campaign">politics</a>'
        raise OSError("Private access details")

    at = datetime(2026, 12, 21, 12, tzinfo=g.ATL)
    items, failed = g.collect(service.settings, at, at, at + timedelta(minutes=30), 1, get)
    assert not items and "MARTA" in failed and "GPB" not in failed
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
    service.settings.update({"radio_news": True})
    b.tick(p, clock=lambda: at - 3601, collect=feed)
    assert not calls
    b.tick(p, clock=lambda: at - 60, collect=feed)
    b.tick(radio.Presenter(service), clock=lambda: at, collect=feed)
    assert len(calls) == 1
    row = service.db.conn().execute("SELECT * FROM bulletins").fetchone()
    data = json.loads(row["detail"])
    assert data["skipped"] == ["PCC"] and 30 <= data["seconds"] <= 60
    assert data["opening"] == "سلام. ساعت دوازده و نیمه و از رادیو دورنا، خبرهای جورجیا رو می‌شنوید."
    assert data["closing"] == "این بود خبرهای این ساعتِ جورجیا. برمی‌گردیم به موسیقی."
    segments = len(data["items"]) + 2
    assert data["seconds"] == round(8 * segments + 0.12 * (segments - 1), 1)
    (segment,) = b.available(service, at)
    assert segment["start"] == at and segment["clip"] == row["clip"]
    assert not b.available(service, at + 1800)
    service.settings.update({"radio_news": False})
    assert not b.available(service, at)


def test_bulletin_clock_uses_slot_and_custom_station():
    assert b.introduction(datetime(2026, 12, 21, 17, 30, tzinfo=g.ATL), "رادیو من") == (
        "سلام. ساعت پنج و نیمه و از رادیو من، خبرهای جورجیا رو می‌شنوید."
    )
    assert b.introduction(datetime(2026, 12, 21, 0, 15, tzinfo=g.ATL), "رادیو من") == (
        "سلام. ساعت دوازده و ربع است. از رادیو من، خبرهای جورجیا رو می‌شنوید."
    )


def test_peach_story_has_context_without_fixed_chill_counts():
    at = datetime(2026, 12, 21, 12, tzinfo=g.ATL)
    raw = '<a href="/news/2026/12/20/peach-trees-are-running-behind-on-chill-hours">story</a>'
    story, = g.features("GPB", raw, at, 3)
    assert "درخت هلو" in story.text and "شکوفه" in story.text
    assert "به گزارش رادیوی عمومی جورجیا" in story.text and "درخت‌های هلو" in story.text
    assert "نود" not in story.text


def test_empty_news_does_not_play_an_old_bulletin_and_retries(service, monkeypatch):
    p = presenter(service, monkeypatch)
    service.settings.update({"radio_news": True})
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
