"""How often each song is sung (the Library's Most played / Least played): counted by the player
(app.js, PLAY_COUNTS_AFTER) on the screens of this server."""

import re
from pathlib import Path

from fastapi.testclient import TestClient

from karaoke import server, web

APP = Path(__file__).parent.parent / "karaoke" / "static" / "app.js"


def _songs(service, n):
    for i in range(n):
        service.db.add_song(f"s{i}", f"Song {i}", "Singer", f"/s{i}.mp3", None, False, 60.0,
                            "ready")


def test_plays_are_counted_and_listed_with_the_last_time(service):
    _songs(service, 3)
    with TestClient(server.create_app(service, start_pipeline=False)) as c:
        listed = {s["id"]: s for s in c.get("/api/songs").json()["songs"]}
        assert (listed["s0"]["plays"], listed["s0"]["last_played"]) == (0, None)
        assert c.get("/api/songs").json()["plays_since"] is None
        for device in ("tv", "phone", "tv"):
            got = c.post("/api/songs/s1/played", json={"device": device})
            assert got.status_code == 200
        assert got.json()["plays"] == 3 and got.json()["last_played"]
        c.post("/api/songs/s2/played", json={"device": "computer"})
        answer = c.get("/api/songs").json()
        listed = {s["id"]: s for s in answer["songs"]}
        assert [listed[i]["plays"] for i in ("s0", "s1", "s2")] == [0, 3, 1]
        assert answer["plays_since"] <= listed["s1"]["last_played"]
        assert c.post("/api/songs/s1/played", json={"device": "fridge"}).status_code == 400
        assert c.post("/api/songs/nope/played", json={"device": "tv"}).status_code == 404


def test_a_play_does_not_publish_again_and_a_deleted_song_takes_its_plays(service):
    _songs(service, 2)
    mark = web.library_mark(service)
    service.record_play("s0", "tv")
    assert web.library_mark(service) == mark  # the web player has nothing new to get
    service.db.delete_song("s0")
    assert service.db.plays() == {}


def test_the_player_counts_a_play_once_after_the_same_time_everywhere():
    js = APP.read_text(encoding="utf-8")
    assert re.search(r"const PLAY_COUNTS_AFTER = 30;", js)
    devices = re.search(r'const PLAY_DEVICE = WEB \? "web" : TV \? "tv" : PHONE_APP \? "phone" : '
                        r'BIG_SCREEN \? "computer" : "browser";', js)
    from karaoke.service import Service
    # car: Android Auto, counted on the website like the web player (web.count_plays).
    assert devices and Service.PLAY_DEVICES == ("tv", "phone", "computer", "browser", "web",
                                                "car")
