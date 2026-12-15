"""The song list, asked for every few seconds by every screen: small, and not sent again while
it is the same."""

from fastapi.testclient import TestClient

from karaoke import server


def test_the_same_list_is_not_sent_again_and_it_is_gzipped(service, tone_mp3):
    service.add_file(tone_mp3, enqueue=False)
    for i in range(20):
        service.db.add_song(f"s{i}", f"Song {i}", "Singer", f"/s{i}.mp3", None, False, 60.0,
                            "ready")
    with TestClient(server.create_app(service, start_pipeline=False)) as c:
        first = c.get("/api/songs", headers={"Accept-Encoding": "gzip"})
        assert first.status_code == 200 and first.headers["content-encoding"] == "gzip"
        assert first.json()["songs"][0]["title"]  # the client undoes the gzip
        tag = first.headers["etag"]
        again = c.get("/api/songs", headers={"If-None-Match": tag})
        assert again.status_code == 304 and not again.content
        service.db.update_song(first.json()["songs"][0]["id"], title="Another title")
        changed = c.get("/api/songs", headers={"If-None-Match": tag})
        assert changed.status_code == 200 and changed.headers["etag"] != tag
