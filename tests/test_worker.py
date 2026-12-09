import io
import json

from karaoke import worker


class FakeWorker:
    """Behaves like WorkerProcess: runs songs until it 'dies', then reports an exit code."""

    def __init__(self, log, die_on=None, exit_code=0):
        self.log, self.die_on, self.exit_code = log, die_on, exit_code
        self.closed = False

    def run(self, song_id, from_step):
        assert not self.closed, "used after close"
        self.log.append(("run", song_id, from_step))
        if song_id == self.die_on:
            self.exit_code = -9
            return None
        return "ready"

    def close(self, timeout):
        self.closed = True
        self.log.append(("close", self.exit_code))
        return self.exit_code


class FakeRuntime:
    """Stands in for runtime.Runtime: the AI components are 'installed' at /ai/python."""

    def __init__(self, error=None):
        self.error, self.calls = error, 0

    def builtin(self):
        return False

    def ensure(self):
        from karaoke.runtime import RuntimeSetupError

        self.calls += 1
        if self.error:
            raise RuntimeSetupError(self.error)
        return "/ai/python"


def _pipe(service, log, **kw):
    from karaoke.pipeline import Pipeline

    pipe = Pipeline(service)
    pipe.runtime = FakeRuntime()
    pipe.spawn_worker = lambda python: log.append(("spawn", python)) or FakeWorker(log, **kw)
    return pipe


def _songs(service, tone_mp3, tmp_path, n):
    ids = []
    for i in range(n):
        f = tmp_path / f"song{i}.mp3"
        f.write_bytes(tone_mp3.read_bytes())
        ids.append(service.add_file(f, enqueue=False)["id"])
    return ids


def test_queued_songs_share_one_worker_that_exits_when_queue_is_empty(service, tone_mp3,
                                                                      tmp_path):
    a, b = _songs(service, tone_mp3, tmp_path, 2)
    log = []
    pipe = _pipe(service, log)
    pipe.enqueue(a, "extract")
    pipe.enqueue(b, "separate")
    pipe._run_batch_in_worker(pipe._take(block=False))
    assert log == [("spawn", "/ai/python"), ("run", a, "extract"), ("run", b, "separate"),
                   ("close", 0)]
    assert pipe._take(block=False) is None


def test_worker_crash_fails_that_song_and_a_new_worker_runs_the_next(service, tone_mp3,
                                                                     tmp_path):
    a, b = _songs(service, tone_mp3, tmp_path, 2)
    log = []
    pipe = _pipe(service, log, die_on=a)
    pipe.enqueue(a, "extract")
    pipe.enqueue(b, "extract")
    service.db.set_step(a, "separate", "running")  # the worker died during this step
    pipe._run_batch_in_worker(pipe._take(block=False))
    assert log == [("spawn", "/ai/python"), ("run", a, "extract"), ("close", -9),
                   ("spawn", "/ai/python"), ("run", b, "extract"), ("close", 0)]
    song = service.get_song(a)
    assert song["status"] == "error"
    assert "exit code -9" in song["error"] and "out of memory" in song["error"]
    assert song["error"].startswith("separate:")
    step = next(s for s in song["steps"] if s["name"] == "separate")
    assert step["status"] == "error"


def test_worker_that_cannot_start_fails_the_song_visibly(service, tone_mp3, tmp_path):
    (a,) = _songs(service, tone_mp3, tmp_path, 1)
    from karaoke.pipeline import Pipeline

    pipe = Pipeline(service)
    pipe.runtime = FakeRuntime()

    def no_worker(python):
        raise OSError("fork failed")

    pipe.spawn_worker = no_worker
    pipe.enqueue(a, "extract")
    pipe._run_batch_in_worker(pipe._take(block=False))
    song = service.get_song(a)
    assert song["status"] == "error" and "Could not start" in song["error"]


def test_ai_components_that_cannot_install_fail_the_songs_visibly(service, tone_mp3,
                                                                  tmp_path):
    a, b = _songs(service, tone_mp3, tmp_path, 2)
    log = []
    pipe = _pipe(service, log)
    pipe.runtime = FakeRuntime(error="Couldn't download the AI components. Check the internet")
    pipe.enqueue(a, "extract")
    pipe.enqueue(b, "extract")
    pipe._run_batch_in_worker(pipe._take(block=False))
    assert log == []  # no worker without the AI components
    assert pipe.runtime.calls == 2  # each song tried again (the network may be back)
    for sid in (a, b):
        song = service.get_song(sid)
        assert song["status"] == "error" and "Check the internet" in song["error"]


def test_in_process_mode_without_ai_libraries_fails_the_song_visibly(service, tone_mp3):
    from karaoke.pipeline import Pipeline

    song = service.add_file(tone_mp3, enqueue=False)
    service.settings.update({"worker_process": False})
    pipe = Pipeline(service)
    pipe.runtime = FakeRuntime()  # AI libraries live in their own environment
    pipe.enqueue(song["id"], "extract")
    pipe._run_job(pipe._take(block=False))
    stored = service.get_song(song["id"])
    assert stored["status"] == "error" and "separate process" in stored["error"]


def test_worker_serve_processes_each_job_and_reports_status(service, tone_mp3, monkeypatch):
    from karaoke.pipeline import Pipeline

    song = service.add_file(tone_mp3, enqueue=False)
    seen = []

    def fake_process(self, song_id, from_step):
        seen.append((song_id, from_step, self.svc.settings["stem_bitrate"]))
        self.db.update_song(song_id, status="ready")

    monkeypatch.setattr(Pipeline, "_process", fake_process)
    service.settings.update({"stem_bitrate": 128})  # saved by the UI while the worker runs
    jobs = io.StringIO(json.dumps({"song_id": song["id"], "from_step": "align"}) + "\n\n")
    out = io.StringIO()
    worker.serve(jobs, out)
    assert seen == [(song["id"], "align", 128)]
    assert json.loads(out.getvalue()) == {"song_id": song["id"], "status": "ready"}


def test_real_worker_process_runs_a_song_and_exits(service, tone_mp3):
    """One real child process: protocol, stdout hygiene, shared database and clean exit."""
    from karaoke.pipeline import WorkerProcess

    song = service.add_file(tone_mp3, enqueue=False)  # no lyrics yet, so align fails fast
    w = WorkerProcess()
    assert w.run(song["id"], "align") == "error"
    assert w.close(timeout=30) == 0
    stored = service.get_song(song["id"])
    assert stored["status"] == "error" and "No lyrics to align" in stored["error"]
