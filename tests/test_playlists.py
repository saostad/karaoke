"""Playlists kept on the server, so the phone, the TV and the computer have the same ones."""

from fastapi.testclient import TestClient

from karaoke import server


def client(service):
    return TestClient(server.create_app(service, start_pipeline=False))


def test_a_playlist_made_on_one_device_is_on_the_others(service, tone_mp3):
    song = service.add_file(tone_mp3, enqueue=False)
    with client(service) as phone, client(service) as tv:
        assert phone.get("/api/playlists").json() == {"playlists": [], "deleted": []}
        made = phone.put("/api/playlists/ab12cd34", json={
            "name": "  Party  ", "songs": [{"id": song["id"], "title": "old title"},
                                           {"id": "gone123", "title": "A song", "artist": "X"},
                                           {"id": song["id"]}]})
        assert made.status_code == 200
        got = tv.get("/api/playlists").json()
    (p,) = got["playlists"]
    assert (p["id"], p["name"]) == ("ab12cd34", "Party")
    # The server's title for its songs; one it doesn't have keeps what was sent. Once each.
    assert p["songs"] == [{"id": song["id"], "title": song["title"], "artist": song["artist"]},
                          {"id": "gone123", "title": "A song", "artist": "X"}]


def test_changes_and_order(service):
    with client(service) as c:
        c.put("/api/playlists/first1", json={"name": "One", "songs": []})
        c.put("/api/playlists/second2", json={"name": "Two", "songs": []})
        c.put("/api/playlists/first1", json={"name": "Uno", "songs": [{"id": "s1"}]})
        lists = c.get("/api/playlists").json()["playlists"]
    assert [(p["name"], len(p["songs"])) for p in lists] == [("Uno", 1), ("Two", 0)]


def test_a_deleted_playlist_is_not_brought_back_by_a_device_that_was_away(service):
    with client(service) as c:
        c.put("/api/playlists/party99", json={"name": "Party", "songs": []})
        assert c.delete("/api/playlists/party99").status_code == 200
        again = c.put("/api/playlists/party99", json={"name": "Party", "songs": [{"id": "s1"}]})
        assert again.json() == {"id": "party99", "deleted": True}
        assert c.get("/api/playlists").json() == {"playlists": [], "deleted": ["party99"]}


def test_bad_playlists_are_refused(service):
    with client(service) as c:
        put = lambda pid, data: c.put(f"/api/playlists/{pid}", json=data).status_code  # noqa: E731
        assert put("x", {"name": "A", "songs": []}) == 400
        assert put("abcd1234", {"name": " ", "songs": []}) == 400
        assert put("abcd1234", {"name": "A", "songs": "s1"}) == 400
        assert c.delete("/api/playlists/a-b").status_code in (400, 404)
