"""Finding lyrics on websites (karaoke/websites.py and lookup.py). FakeWeb stands in for all of
them: pages with menus around the lyrics, searches that need every word, robots.txt, refusals."""

import io
import re
import urllib.error
import urllib.parse
from email.message import Message

import pytest
from test_correct import HAFEZ, SAADI, heard

from karaoke import lookup
from karaoke.config import LYRICS_SITES, SettingsValidationError
from karaoke.correct import MatchOptions
from karaoke.download import LinkInfo
from karaoke.lyrics import Lyrics
from karaoke.websites import SITES, USER_AGENT, NotThere, Web, page_text

MISHEARD = heard("بنی آدم اعزای یکدیگرند که در آفرینش ز یک گوهرن", "چو عضوی به درد آورد روزگار")
MENU = "خانه\nخوانندگان\nآهنگ های جدید\nتماس با ما"


def options(**changes):
    base = dict(min_match=0.4, good_match=0.75, max_searches=12, youtube_results=8,
                youtube_length=0.15, timeout=15.0, match=MatchOptions(), sites=LYRICS_SITES,
                max_pages=20, pages_per_search=3, heard_lines=3, heard_words=4, pause=1.0)
    return lookup.LookupOptions(**(base | changes))


class Response(io.BytesIO):
    def __init__(self, text, status=200):
        super().__init__(text.encode())
        self.status, self.headers = status, Message()
        self.headers["Content-Type"] = "text/html; charset=utf-8"


class FakeWeb:
    """`pages`: address -> lyrics. A search finds pages whose address or lyrics have every word;
    `names` adds words a page is also found by (its Persian title)."""

    def __init__(self, pages=None, names=None, refuse=None, robots=""):
        self.pages, self.names = pages or {}, names or {}
        self.refuse, self.robots = refuse or {}, robots
        self.opened: list[str] = []
        self.searches: list[tuple[str, str]] = []
        self.slept: list[float] = []

    def open(self, req, timeout):
        assert req.get_header("User-agent") == USER_AGENT and timeout == 15.0
        assert req.full_url.isascii()  # urllib can't send anything else
        url = urllib.parse.urlsplit(req.full_url)
        if url.path == "/robots.txt":
            return Response(self.robots)
        self.opened.append(req.full_url)
        status = self.refuse.get(url.netloc)
        if isinstance(status, Exception):
            raise status
        if status and status >= 400:
            raise urllib.error.HTTPError(req.full_url, status, "no", Message(), io.BytesIO())
        if status:
            return Response("<p>Are you a person?</p>", status)
        if "search" in url.path:
            (q,) = urllib.parse.parse_qs(url.query)["q"]
            self.searches.append((url.netloc, q))
            hits = [p for p, text in self.pages.items() if urllib.parse.urlsplit(p).netloc ==
                    url.netloc and all(w in f"{p} {text} {self.names.get(p, '')}".lower()
                                       for w in q.lower().split())]
            if url.netloc == "genius.com":
                return Response(str([{"url": p} for p in hits]).replace("'", '"'))
            links = "".join(f'<a href="{urllib.parse.urlsplit(p).path}">…</a>' for p in hits)
            return Response(f'<a href="/artists">خوانندگان</a>{links}')
        if req.full_url not in self.pages:
            raise urllib.error.HTTPError(req.full_url, 404, "no", Message(), io.BytesIO())
        menu, lyrics = (t.replace("\n", "<br>") for t in (MENU, self.pages[req.full_url]))
        return Response(f"<head><title>x</title></head><nav>{menu}</nav><p>Lyrics</p>"
                        f"<div>{lyrics}</div><script>var a = 'بنی آدم';</script><p>{menu}</p>")

    def client(self):
        return Web(15.0, 1.0, opener=self.open, sleep=self.slept.append)


class NoLrclib:
    def search(self, query):
        return []


def find(web, song, youtube=(), **changes):
    return lookup.find(MISHEARD, song, options(**changes), lambda w, n: list(youtube),
                       NoLrclib(), web.client())


def test_every_site_offered_in_settings_can_be_read():
    assert set(LYRICS_SITES) == set(SITES)
    assert all(s.guess or (s.search and s.song) for s in SITES.values())


def test_the_lyrics_are_cut_out_of_the_page():
    web = FakeWeb({"https://iranian.fi/song/saadi-bani-adam": SAADI})
    found, search = find(web, lookup.Song("Bani Adam", "Saadi"))
    ref = found.reference
    assert (ref.provider, ref.url) == ("web", "https://iranian.fi/song/saadi-bani-adam")
    assert set(ref.text.split("\n")) <= set(SAADI.split("\n"))  # no menu around it
    assert found.match.score > 0.9 and search.sites == ["iranian.fi"]


def test_the_persian_title_comes_from_what_other_uploads_agree_on():
    page = "https://www.appahangx.com/song/75"
    web = FakeWeb({page: SAADI}, names={page: "گلستان سعدی"})
    uploads = [LinkInfo("a", "Golestan [Live in Sydney]", "Saadi", 300.0),
               LinkInfo("b", "Golestan | سعدی - گلستان (اجرای خصوصی)", "Saadi", 500.0),
               LinkInfo("c", "Golestan, كاور از دوست من گلستان سعدي", None, 90.0),
               LinkInfo("d", "Boostan | سعدی - بوستان", "Saadi", 200.0)]
    found, _ = find(web, lookup.Song("Golestan [Official Video]", "Saadi", 200.0), uploads)
    assert found.reference.url == page
    assert ("www.appahangx.com", "سعدی گلستان") in web.searches


def test_a_site_whose_search_is_closed_is_asked_for_the_songs_own_address():
    page = "https://lyricstranslate.com/en/saadi-bani-adam-lyrics"
    web = FakeWeb({page: SAADI})
    found, _ = find(web, lookup.Song("Bani Adam (Official Video)", "Saadi"))
    assert found.reference.url == page
    assert "lyricstranslate.com" not in {host for host, _ in web.searches}


def test_a_song_with_an_unknown_title_is_found_by_the_words_heard():
    web = FakeWeb({"https://genius.com/Hafez-ghazal-1-lyrics": HAFEZ,
                   "https://genius.com/Saadi-golestan-lyrics": SAADI})
    found, _ = find(web, lookup.Song("Video 0042"))
    assert found.reference.url == "https://genius.com/Saadi-golestan-lyrics"
    found, search = find(FakeWeb(web.pages), lookup.Song("Video 0042"), heard_lines=0)
    assert found is None
    sung = " ".join(ln.text for ln in MISHEARD.lines)
    assert not any(q in sung for q in search.queries)  # turned off: no heard word is sent


def test_another_song_with_the_same_title_is_not_used():
    web = FakeWeb({"https://iranian.fi/song/hafez-bani-adam": HAFEZ})
    found, search = find(web, lookup.Song("Bani Adam", "Saadi"), heard_lines=0)
    assert found is None and search.best_score < 0.2


@pytest.mark.parametrize(("status", "why"), [
    (403, "iranian.fi refused the search (403)"), (202, "iranian.fi refused the search (202)"),
    (500, "iranian.fi answered with an error (500)"),
    (TimeoutError("slow"), "iranian.fi could not be reached"),
])
def test_a_site_that_refuses_is_left_alone_and_the_others_go_on(caplog, status, why):
    web = FakeWeb({"https://genius.com/Saadi-golestan-lyrics": SAADI},
                  refuse={"iranian.fi": status})
    found, search = find(web, lookup.Song("Video 0042"))
    assert found is not None and search.problems == [why]
    assert sum("iranian.fi" in u for u in web.opened) == 1
    assert any(getattr(r, "fallback", False) and r.site == "iranian.fi" for r in caplog.records)


def test_robots_txt_is_followed():
    web = FakeWeb({"https://iranian.fi/song/saadi-bani-adam": SAADI},
                  robots="User-agent: *\nDisallow: /search\nDisallow: /song/")
    found, search = find(web, lookup.Song("Bani Adam", "Saadi"), sites=("iranian.fi",))
    assert found is None and web.opened == []
    assert search.problems == ["iranian.fi can't be searched by apps any more"]
    with pytest.raises(NotThere):
        web.client().page(SITES["iranian.fi"], "https://iranian.fi/song/saadi-bani-adam")


def test_pages_are_limited_and_requests_to_one_site_spaced_out():
    pages = {f"https://iranian.fi/song/bani-adam-{i}": f"{HAFEZ}\nصفحه {'ی' * i}"
             for i in range(30)}
    web = FakeWeb(pages)
    find(web, lookup.Song("Bani Adam"), sites=("iranian.fi",), pages_per_search=20, max_pages=5)
    assert len([u for u in web.opened if "/song/" in u]) == 5
    assert web.slept == [1.0] * len(web.opened)  # robots.txt came first


def test_page_text_keeps_the_lines_a_reader_sees():
    page = ("<html><head><title>t</title><body><p>یک <b>دو</b>\n</p>"
            "<div>سه<br/>چهار &amp; پنج</div><pre>شش\nهفت</pre>"
            "<style>p{}</style><span>\n هشت\n</span><span>نه</span>")
    assert page_text(page) == "یک دو\nسه\nچهار & پنج\nشش\nهفت\nهشت نه"


def test_pieces_of_the_heard_words_come_from_all_over_the_song():
    song = heard(*(f"کلمه{i} و از مثنوی{i} به" for i in range(9)))
    pieces = lookup.heard_lines(song, 3, 2)
    assert len(pieces) == 3 and all(len(p.split()) == 2 for p in pieces)
    assert [int(re.search(r"\d", p)[0]) // 3 for p in pieces] == [0, 1, 2]
    assert lookup.heard_lines(Lyrics([]), 3, 4) == lookup.heard_lines(song, 0, 4) == []


def test_only_known_sites_can_be_chosen(service):
    got = service.settings.update({"words_check_sites": "genius.com,iranian.fi, genius.com"})
    assert got["words_check_sites"] == "genius.com, iranian.fi"
    with pytest.raises(SettingsValidationError, match="example.com"):
        service.settings.update({"words_check_sites": "example.com"})
