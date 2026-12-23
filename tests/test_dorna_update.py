import base64
import hashlib
import json
import zipfile

import pytest

from scripts import dorna_update as agent


def test_single_commit_updates_only_the_consumer_pin(monkeypatch):
    old = dict(tag="v2.57.0", core="a")
    pin = dict(tag="v2.58.0", core="b")
    calls = []

    def api(repo, path, body=None):
        assert repo == "readly"
        if body is None:
            assert path == "contents/dorna.json?ref=main"
            return {"sha": "old-blob", "content": base64.b64encode(json.dumps(old).encode())}
        assert path == "contents/dorna.json"
        assert body["branch"] == "main"
        assert body["sha"] == "old-blob"
        old.update(json.loads(base64.b64decode(body["content"])))
        calls.append(old.copy())

    monkeypatch.setattr(agent, "api", api)
    agent.update_pin("readly", pin)
    agent.update_pin("readly", pin)
    agent.update_pin("readly", dict(pin, tag="v2.59.0"))
    with pytest.raises(ValueError, match="stale"):
        agent.update_pin("readly", dict(tag="v2.57.1", core="c"))
    assert calls == [pin]


def test_no_promotion_during_active_playback(monkeypatch):
    monkeypatch.setattr(agent, "app_version", lambda _: (2, 57, 0))
    monkeypatch.setattr(agent, "stage", lambda *_: pytest.fail("no staging while busy"))
    monkeypatch.setattr(agent, "local", lambda _: {"state": "playing"})
    with pytest.raises(agent.Waiting, match="busy"):
        agent.install({}, None, {"tag": "v2.58.0"})


def test_failure_or_incomplete_check_blocks_publication(monkeypatch):
    jobs = []
    monkeypatch.setattr(agent, "api", lambda *_: {"check_runs": jobs})
    with pytest.raises(agent.Waiting):
        agent.check("readly", "source")
    jobs.append({"status": "completed", "conclusion": "skipped"})
    with pytest.raises(ValueError, match="skipped"):
        agent.check("readly", "source")
    jobs[0].update(status="in_progress")
    with pytest.raises(agent.Waiting):
        agent.check("readly", "source")


def test_mixed_voices_and_code_cannot_reach_phone(tmp_path):
    apk = tmp_path / "phone.apk"
    with zipfile.ZipFile(apk, "w") as z:
        z.writestr("lib/arm64-v8a/libdorna.so", b"native")
        z.writestr("app/readly/persian/speech.json", b"voice")
        z.writestr("app/readly/persian/core.txt", "revision")
    files = {
        k: hashlib.sha256(v).hexdigest()
        for k, v in [("libdorna.so", b"native"), ("speech.json", b"voice")]
    }
    agent.verify_mobile(apk, dict(core="revision", files=files))
    with pytest.raises(ValueError, match="revision"):
        agent.verify_mobile(apk, dict(core="older", files=files))
    files["libdorna.so"] = "wrong"
    with pytest.raises(ValueError, match="libdorna"):
        agent.verify_mobile(apk, dict(core="revision", files=files))


def test_stable_archive_is_append_only(monkeypatch, tmp_path):
    bundle = tmp_path / agent.ZIP
    bundle.write_bytes(b"android")
    sha = agent.digest(bundle)
    assets, uploads = [], []
    monkeypatch.setattr(agent, "api", lambda *_: {"assets": assets})

    def upload(*args):
        assert args[:4] == ("gh", "release", "upload", "dorna-android")
        file = args[4]
        assert file.name == f"dorna-android-arm64-{sha}.zip"
        uploads.append(file.read_bytes())
        assets.append({"name": file.name, "digest": "sha256:" + sha})

    monkeypatch.setattr(agent, "run", upload)
    agent.archive(bundle, sha)
    agent.archive(bundle, sha)
    assets[0]["digest"] = "different"
    with pytest.raises(ValueError, match="archive"):
        agent.archive(bundle, sha)
    assert uploads == [b"android"]


def test_trainer_changes_are_only_generated_persian_assets():
    assert agent.trainer_files(["app/src/main/assets/voice/fa/workout_go.ogg",
                                "tools/voice/persian-readings.json",
                                "app/src/main/java/com/activetrainer/audio/CoachLineData.kt"])
    for other in ("app/src/main/assets/voice/en/workout_go.ogg", "secrets.txt",
                  "tools/voice/build_coach_voice.py", "app/src/main/assets/voice/fa/../../x.ogg"):
        assert not agent.trainer_files(["tools/voice/persian-readings.json", other])


def test_trainer_sync_does_not_touch_unfinished_work(monkeypatch, tmp_path):
    monkeypatch.setattr(agent, "CFG", {"projects": str(tmp_path)}, raising=False)
    calls = []

    def command(*args, **kwargs):
        calls.append(args)
        if args == ("git", "status", "--porcelain"):
            return " M another-file"
        pytest.fail(str(args))

    monkeypatch.setattr(agent, "run", command)
    with pytest.raises(agent.Waiting, match="local edits"):
        agent.trainer({"core": "new"}, tmp_path)
    assert len(calls) == 1
