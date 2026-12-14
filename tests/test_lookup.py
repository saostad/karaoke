"""Finding a song's real lyrics online (karaoke/lookup.py) and the pipeline step that uses them.
LRCLIB is replaced by a fake with its rules: every search word must be in the title, artist or
album, at most 20 results, an identified client, 429 with Retry-After when it is busy."""

import io
import json
import urllib.error
import urllib.parse
from email.message import Message

import pytest
from fastapi.testclient import TestClient
from test_correct import HAFEZ, SAADI, heard
from test_websites import FakeWeb

from karaoke import lookup
from karaoke.correct import MatchOptions
from karaoke.download import Downloaded, LinkError, LinkInfo
from karaoke.lyrics import Lyrics
from karaoke.service import ServiceError

OPTS = lookup.LookupOptions(min_match=0.4, good_match=0.75, max_searches=12, youtube_results=8,
                            youtube_length=0.15, timeout=15.0, match=MatchOptions(),
                            sites=(), max_pages=20, pages_per_search=3, min_alike=0.5,
                            heard_lines=3, heard_words=4, pause=1.0)
MISHEARD = heard("بنی آدم اعزای یکدیگرند که در آفرینش ز یک گوهرن", "چو عضوی به درد آورد روزگار")


class FakeLrclib:
    def __init__(self, *records, busy=0, broken=None):
        self.records = [{"id": i, "trackName": t, "artistName": a, "albumName": "",
                         "plainLyrics": text} for i, (a, t, text) in enumerate(records, 1)]
        self.busy, self.broken = busy, broken
        self.searches: list[str] = []
        self.slept: list[float] = []

    def open(self, req, timeout):
        assert req.get_header("User-agent").startswith("Karaoke/") and timeout == 15.0
        url = urllib.parse.urlsplit(req.full_url)
        assert (url.netloc, url.path) == ("lrclib.net", "/api/search")
        if self.broken:
            raise self.broken
        if self.busy:
            self.busy -= 1
            headers = Message()
            headers["Retry-After"] = "2"
            raise urllib.error.HTTPError(req.full_url, 429, "Too Many", headers, io.BytesIO())
        (q,) = urllib.parse.parse_qs(url.query)["q"]
        self.searches.append(q)
        hits = [r for r in self.records if all(
            w in f"{r['trackName']} {r['artistName']}".lower().split() for w in q.lower().split())]
        return io.BytesIO(json.dumps(hits[:20]).encode())

    def client(self):
        return lookup.Lrclib(15.0, opener=self.open, sleep=self.slept.append)


def no_youtube(words, limit):
    raise AssertionError("YouTube was searched")


def test_the_title_finds_the_song_and_the_singer_does_not_have_to_match():
    site = FakeLrclib(("Someone", "Bani Adam", HAFEZ), ("Other Singer", "Bani Adam", SAADI))
    song = lookup.Song("Bani Adam (Official Video) | سعدی - بنی آدم", "Label Records")
    found, search = lookup.find(MISHEARD, song, OPTS, no_youtube, site.client())
    assert found.reference.artist == "Other Singer" and found.match.score > 0.75
    assert search.queries == ["Label Records Bani Adam", "Bani Adam"]


def test_a_persian_title_is_found_through_the_spelling_of_other_uploads():
    site = FakeLrclib(("Saadi", "Bani Aadam", SAADI))
    asked = []

    def youtube(words, limit):
        asked.append((words, limit))
        return [LinkInfo("u1", "Golestan Full Concert", "Saadi", 3600.0),
                LinkInfo("u2", "Bani Aadam [HQ] بنی آدم", "Saadi", 205.0)]

    found, search = lookup.find(MISHEARD, lookup.Song("سعدی - بنی آدم", None, 200.0), OPTS,
                                youtube, site.client())
    assert found.reference.title == "Bani Aadam"
    assert asked == [("سعدی - بنی آدم", 8)]
    assert search.queries == ["Bani Aadam"]  # not the concert; Persian titles come last


def test_lyrics_in_the_videos_description_need_no_search():
    text = f"Subscribe! https://example.com\nآهنگساز: ناشناس\n\n{SAADI}\n#music"
    found, search = lookup.find(MISHEARD, lookup.Song("Bani Adam", "Saadi", 200.0, text), OPTS,
                                no_youtube, FakeLrclib().client())
    assert found.reference.provider == "video" and search.queries == []


def test_only_other_songs_found_means_nothing_found():
    site = FakeLrclib(("Hafez", "Bani Adam", HAFEZ))
    found, search = lookup.find(MISHEARD, lookup.Song("Bani Adam"), OPTS, lambda w, n: [],
                                site.client())
    assert found is None and search.compared == 1 and search.best_score < 0.1
    assert search.problems == []


def test_a_busy_site_is_asked_once_more_after_the_wait_it_names():
    site = FakeLrclib(("Saadi", "Bani Adam", SAADI), busy=1)
    found, _ = lookup.find(MISHEARD, lookup.Song("Bani Adam"), OPTS, no_youtube, site.client())
    assert found is not None
    assert len(site.slept) == 1 and 2.0 <= site.slept[0] <= 2.6
    site = FakeLrclib(("Saadi", "Bani Adam", SAADI), busy=9)
    found, search = lookup.find(MISHEARD, lookup.Song("Bani Adam", "Saadi"), OPTS, no_youtube,
                                site.client())
    assert found is None and search.problems == ["LRCLIB answered with an error (429)"]
    assert site.busy == 7  # not asked over and over


def test_searches_are_limited_and_spaced_out():
    site = FakeLrclib()
    song = lookup.Song(" | ".join(f"Title{i}" for i in range(30)))
    _, search = lookup.find(MISHEARD, song, OPTS, no_youtube, site.client())
    assert len(site.searches) == 12 and site.slept == [lookup.PAUSE_S] * 11


@pytest.mark.parametrize(("title", "latin", "persian"), [
    ("Googoosh - Do Panjereh OFFICIAL VIDEO | گوگوش - دو پنجره", ["Googoosh", "Do Panjereh"],
     ["گوگوش", "دو پنجره"]),
    ("Viguen & Delkash- Bordi Az Yadam ویگن ـ بردی از یادم",
     ["Viguen Delkash", "Bordi Az Yadam"], ["ویگن", "بردی از یادم"]),
    ("Kojaei [Lyric Video ] ( محسن - کجایی )", ["Kojaei"], ["محسن", "کجایی"]),
])
def test_title_parts(title, latin, persian):
    assert lookup.title_parts(title) == (latin, persian)


def test_titles_typed_on_an_arabic_keyboard_are_written_in_persian_letters_but_arabic_ones_not():
    assert lookup.agreed_words(["دلم براي تو تنگ شده", "دلم برای تو تنگ شده (Live)"],
                               True) == "دلم برای تو تنگ شده"
    assert lookup.agreed_words(["يا حبيبي (Live)", "يا حبيبي"], True) == "يا حبيبي"


# ---------- the pipeline step ---------------------------------------------------------

@pytest.fixture
def song(service, tone_mp3):
    s = service.add_file(tone_mp3, enqueue=False)
    service.db.update_song(s["id"], title="Bani Adam", artist="Saadi")
    service.db.save_lyrics(s["id"], MISHEARD.to_dict(), "whisper", "asr", "estimated timing", None)
    return service.db.song(s["id"])


class FakeYoutube:
    def __init__(self, error=None):
        self.error = error

    def search(self, words, limit, settings):
        if self.error:
            raise self.error
        return []


def check(service, song, site, from_step="transcribe", youtube=None, web=None):
    from karaoke.pipeline import Pipeline

    service.downloader = youtube or FakeYoutube()
    pipe = Pipeline(service)
    pipe.lyrics_site = lambda opts: site.client()
    pipe.websites = lambda opts: (web or FakeWeb()).client()
    ctx = {"song": service.db.song(song["id"]), "dir": service.song_dir(song["id"]),
           "from_step": from_step}
    return pipe._step_correct(ctx), ctx, pipe


def words(service, song):
    return [ln.text for ln in Lyrics.from_dict(service.db.lyrics(song["id"])["data"]).lines]


def test_the_step_fixes_the_words_and_says_where_they_came_from(service, song):
    detail, _, _ = check(service, song, FakeLrclib(("Saadi", "Bani Adam", SAADI)))
    assert words(service, song) == ["بنی آدم اعضای یکدیگرند که در آفرینش ز یک گوهرند",
                                    "چو عضوی به درد آورد روزگار"]
    assert [(c["heard"], c["fixed"]) for c in detail["changes"]] == [
        ("اعزای", "اعضای"), ("گوهرن", "گوهرند")]
    got = service.get_song(song["id"])
    assert got["lyrics"]["source"] == "reference" and got["lyrics"]["model"] == "LRCLIB"
    assert got["lyrics"]["note"].startswith("estimated timing")  # still to be aligned
    assert got["reference"]["provider"] == "lrclib" and got["reference"]["score"] > 0.75
    assert got["notices"] == []


@pytest.mark.parametrize(("site", "youtube", "why"), [
    (FakeLrclib(("Hafez", "Bani Adam", HAFEZ)), None, "no matching lyrics were found online"),
    (FakeLrclib(broken=TimeoutError("slow")), None, "LRCLIB could not be reached"),
    (FakeLrclib(), FakeYoutube(LinkError("not a bot")), "YouTube could not be searched"),
])
def test_without_lyrics_the_words_stay_and_the_user_is_told(service, song, caplog, site, youtube,
                                                            why):
    detail, ctx, pipe = check(service, song, site, youtube=youtube)
    assert detail["_status"] == "skipped" and why in detail["reason"]
    assert words(service, song) == [ln.text for ln in MISHEARD.lines]
    (notice,) = service.get_song(song["id"])["notices"]
    assert notice.startswith("Words not checked") and why in notice
    assert any(getattr(r, "fallback", False) for r in caplog.records)
    assert service.get_song(song["id"])["reference"] is None


def test_lyrics_from_a_website_fix_the_words_and_name_the_page(service, song):
    web = FakeWeb({"https://iranian.fi/song/saadi-bani-adam": SAADI})
    detail, _, _ = check(service, song, FakeLrclib(broken=TimeoutError("slow")), web=web)
    assert words(service, song)[0] == "بنی آدم اعضای یکدیگرند که در آفرینش ز یک گوهرند"
    assert detail["from"] == "iranian.fi" and detail["problems"] == ["LRCLIB could not be reached"]
    got = service.get_song(song["id"])
    assert got["lyrics"]["model"] == "iranian.fi" and got["notices"] == []
    assert got["reference"]["provider"] == "web"
    assert got["reference"]["url"] == "https://iranian.fi/song/saadi-bani-adam"


def test_websites_turned_off_in_settings_are_not_asked(service, song):
    service.settings.update({"words_check_sites": ""})
    web = FakeWeb({"https://iranian.fi/song/saadi-bani-adam": SAADI})
    detail, _, _ = check(service, song, FakeLrclib(), web=web)
    assert detail["_status"] == "skipped" and web.opened == []


def test_lyrics_from_a_person_are_checked_only_when_asked(service, song):
    service.db.save_lyrics(song["id"], MISHEARD.to_dict(), "human", None, None, None)
    site = FakeLrclib(("Saadi", "Bani Adam", SAADI))
    detail, _, _ = check(service, song, site)
    assert detail["_status"] == "skipped" and site.searches == []
    detail, _, _ = check(service, song, site, from_step="correct")
    assert len(detail["changes"]) == 2
    assert service.words_from(song["id"]) == "human"  # so the aligner won't remove lines


def test_turned_off_in_settings(service, song):
    service.settings.update({"words_check": False})
    site = FakeLrclib(("Saadi", "Bani Adam", SAADI))
    detail, _, _ = check(service, song, site)
    assert "turned off" in detail["reason"] and site.searches == []


def test_an_edit_made_during_the_check_is_kept(service, song):
    site = FakeLrclib(("Saadi", "Bani Adam", SAADI))
    real_open = site.open

    def edit_meanwhile(req, timeout):
        service.db.save_lyrics(song["id"], heard("متن من").to_dict(), "human", None, None, None)
        return real_open(req, timeout)

    site.open = edit_meanwhile
    detail, _, _ = check(service, song, site)
    assert detail["_status"] == "skipped" and words(service, song) == ["متن من"]
    assert any("edit was kept" in n for n in service.get_song(song["id"])["notices"])


def test_checking_again_starts_from_what_was_heard(service, song):
    check(service, song, FakeLrclib(("Saadi", "Bani Adam", SAADI)))
    service.db.save_lyrics(song["id"], service.db.lyrics(song["id"])["data"], "aligner", "ctc",
                           "aligned", None)
    assert service.before_check(song["id"])["version"] == 1
    detail, _, _ = check(service, song, FakeLrclib(("Saadi", "Bani Adam", SAADI)), "correct")
    assert detail["checked_version"] == 1 and len(detail["changes"]) == 2


def test_nothing_found_on_a_finished_song_leaves_its_timing_alone(service, song):
    service.db.save_lyrics(song["id"], MISHEARD.to_dict(), "aligner", "ctc", "aligned", None)
    detail, ctx, pipe = check(service, song, FakeLrclib(), "correct")
    assert detail["checked_version"] == 1  # what was heard, not its timed lines
    assert pipe._step_align(ctx)["reason"] == "The words did not change"
    assert service.db.song(song["id"])["lyrics_version"] == 2


def test_the_downloaded_videos_description_is_kept_for_the_check(service, tone_mp3):
    from karaoke.pipeline import Pipeline

    service.db.add_song("v1", "Bani Adam", "Saadi", "link:u", None, False, 0, "queued", "u")

    class Downloader(FakeYoutube):
        def download(self, url, dest, settings):
            return Downloaded(tone_mp3, LinkInfo(url, "Bani Adam", "Saadi", 2.0), {}, [],
                              description=SAADI)

    service.downloader = Downloader()
    Pipeline(service)._step_download({"song": service.db.song("v1")})
    service.db.save_lyrics("v1", MISHEARD.to_dict(), "whisper", "asr", None, None)
    detail, _, _ = check(service, {"id": "v1"}, FakeLrclib())
    assert detail["from"] == "the video's description" and len(detail["changes"]) == 2


# ---------- asking for it (UI, agents) --------------------------------------------------

def test_pasted_lyrics_fix_the_words(service, song):
    from karaoke import server

    with TestClient(server.create_app(service, start_pipeline=False)) as c:
        url = f"/api/songs/{song['id']}/check-words"
        lrc = "\n".join(f"[00:0{i}.00]{line}" for i, line in enumerate(SAADI.splitlines()))
        res = c.post(url, json={"text": lrc, "source": "agent", "model": "m-1"})
        assert res.status_code == 200
        assert c.post(url, json={"text": "  \n"}).status_code == 400
        assert c.post(url, json={"text": "x", "source": "whisper"}).status_code == 400
    assert service.get_song(song["id"])["status"] == "queued"
    site = FakeLrclib()
    detail, _, _ = check(service, song, site, "correct")
    assert site.searches == [] and detail["provider"] == "agent"
    assert service.get_song(song["id"])["reference"]["model"] == "m-1"


def test_pasted_lyrics_of_another_song_are_refused_with_the_reason(service, song):
    service.check_words(song["id"], HAFEZ)
    detail, _, _ = check(service, song, FakeLrclib(), "correct")
    assert "Are they for this song?" in detail["reason"]
    assert words(service, song) == [ln.text for ln in MISHEARD.lines]


def test_looking_online_again_forgets_the_pasted_lyrics(service, song):
    service.check_words(song["id"], HAFEZ)
    service.check_words(song["id"])
    assert service.db.references(song["id"]) == []


def test_an_earlier_version_can_be_used_again(service, song):
    check(service, song, FakeLrclib(("Saadi", "Bani Adam", SAADI)))
    res = service.restore_lyrics(song["id"], 1, expected_version=2)
    assert res["version"] == 3 and res["realign"]  # v1 has only estimated times
    got = service.get_song(song["id"])
    assert words(service, song) == [ln.text for ln in MISHEARD.lines]
    assert got["lyrics"]["source"] == "whisper" and got["reference"] is None
    with pytest.raises(ServiceError, match="no version 9"):
        service.restore_lyrics(song["id"], 9)
    with pytest.raises(ServiceError, match="changed since"):
        service.restore_lyrics(song["id"], 1, expected_version=1)


def test_songs_without_words_cannot_be_checked(service, tone_mp3):
    s = service.add_file(tone_mp3, enqueue=False)
    with pytest.raises(ServiceError, match="process it first"):
        service.check_words(s["id"])
