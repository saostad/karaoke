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
    # The server's title for its songs, once each; one it doesn't have is left out.
    assert p["songs"] == [{"id": song["id"], "title": song["title"], "artist": song["artist"]}]


def test_a_song_deleted_from_the_library_leaves_every_playlist(service, tone_mp3, tmp_path):
    keep = service.add_file(tone_mp3, enqueue=False)
    other = tmp_path / "other.mp3"
    other.write_bytes(tone_mp3.read_bytes())
    gone = service.add_file(other, enqueue=False)
    both = [{"id": keep["id"]}, {"id": gone["id"]}]
    with client(service) as c:
        c.put("/api/playlists/party99", json={"name": "Party", "songs": both})
        c.put("/api/playlists/quiet99", json={"name": "Quiet", "songs": both[1:]})
        assert c.delete(f"/api/songs/{gone['id']}").status_code == 200
        lists = {p["name"]: [r["id"] for r in p["songs"]]
                 for p in c.get("/api/playlists").json()["playlists"]}
        assert lists == {"Party": [keep["id"]], "Quiet": []}
        # A device that was away sends its old copy: the deleted song stays out.
        c.put("/api/playlists/party99", json={"name": "Party", "songs": both})
        (party, _) = c.get("/api/playlists").json()["playlists"]
    assert [r["id"] for r in party["songs"]] == [keep["id"]]


def test_changes_and_order(service):
    with client(service) as c:
        c.put("/api/playlists/first1", json={"name": "One", "songs": []})
        c.put("/api/playlists/second2", json={"name": "Two", "songs": []})
        c.put("/api/playlists/first1", json={"name": "Uno", "songs": []})
        lists = c.get("/api/playlists").json()["playlists"]
    assert [p["name"] for p in lists] == ["Uno", "Two"]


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
