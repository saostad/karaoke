import sys
import types

from karaoke import align, memory, separate, transcribe


def test_release_models_empties_every_cache(monkeypatch):
    for mod in (separate, transcribe, align):
        monkeypatch.setattr(mod, "_cache", {("k",): object()})
    holder = types.SimpleNamespace(model=object(), model_path="whisper")
    monkeypatch.setitem(sys.modules, "mlx_whisper.transcribe",
                        types.SimpleNamespace(ModelHolder=holder))
    cleared = []
    monkeypatch.setitem(sys.modules, "mlx.core",
                        types.SimpleNamespace(clear_cache=lambda: cleared.append(True)))
    assert memory.release_models() == 4
    assert separate._cache == transcribe._cache == align._cache == {}
    assert holder.model is None and holder.model_path is None
    assert cleared == [True]


def _pipeline(service, monkeypatch, released):
    from karaoke.pipeline import Pipeline

    pipe = Pipeline(service)
    monkeypatch.setattr(memory, "release_models", lambda: released.append(True) or 0)
    for name in ("extract", "separate", "transcribe", "correct", "align"):
        monkeypatch.setattr(pipe, f"_step_{name}", lambda ctx: {})
    return pipe


def test_pipeline_frees_models_after_every_step(service, tone_mp3, monkeypatch):
    song = service.add_file(tone_mp3, enqueue=False)
    released: list[bool] = []
    _pipeline(service, monkeypatch, released)._process(song["id"], "extract")
    assert len(released) == 5
    assert service.db.song(song["id"])["status"] == "ready"


def test_pipeline_frees_models_when_a_step_fails(service, tone_mp3, monkeypatch):
    song = service.add_file(tone_mp3, enqueue=False)
    released: list[bool] = []
    pipe = _pipeline(service, monkeypatch, released)

    def boom(ctx):
        raise RuntimeError("out of memory")

    monkeypatch.setattr(pipe, "_step_separate", boom)
    pipe._process(song["id"], "extract")
    assert len(released) == 2  # extract, then the failed separate
    assert service.db.song(song["id"])["status"] == "error"


def test_keeping_models_loaded_is_a_setting(service, tone_mp3, monkeypatch):
    service.settings.update({"free_models_after_step": False})
    song = service.add_file(tone_mp3, enqueue=False)
    released: list[bool] = []
    _pipeline(service, monkeypatch, released)._process(song["id"], "extract")
    assert released == []


def test_failure_to_free_memory_is_shown_not_fatal(service, tone_mp3, monkeypatch):
    song = service.add_file(tone_mp3, enqueue=False)
    pipe = _pipeline(service, monkeypatch, [])

    def broken():
        raise RuntimeError("allocator busy")

    monkeypatch.setattr(memory, "release_models", broken)
    pipe._process(song["id"], "extract")
    stored = service.db.song(song["id"])
    assert stored["status"] == "ready"
    assert any("Could not free memory" in n for n in stored["notices"])


def _align_pipeline(service, tone_mp3, monkeypatch, source):
    """A song whose lyrics have one sung line and one made-up line, from `source`."""
    import numpy as np

    from karaoke import align as A
    from karaoke.lyrics import Lyrics
    from karaoke.pipeline import Pipeline

    song = service.add_file(tone_mp3, enqueue=False)
    lyrics = Lyrics.from_dict({"lines": [
        {"words": [{"text": "اب", "start": 0.0, "end": 0.2}]},
        {"words": [{"text": "تتت", "start": 1.0, "end": 2.0}]},
    ]})
    service.db.save_lyrics(song["id"], lyrics.to_dict(), source, "m", None, None)
    vocab = {"<pad>": 0, "|": 1, "ا": 2, "ب": 3, "ت": 4}
    lp = np.full((100, 5), -10.0, dtype=np.float32)
    lp[np.arange(100), [0, 2, 2, 0, 3, 3, 0, 0, 0, 0] + [0] * 90] = -0.01
    em = A.Emissions(lp, 0.02, vocab, blank_id=0, delim_id=1, model_id="ctc")
    monkeypatch.setattr(A, "compute_emissions", lambda *a, **k: em)
    pipe = Pipeline(service)
    monkeypatch.setattr(pipe, "_vocals16k", lambda ctx: np.zeros(32000, dtype=np.float32))
    ctx = {"song": service.db.song(song["id"]), "dir": service.song_dir(song["id"])}
    return song, pipe, ctx


def test_align_removes_unheard_machine_lines_with_a_notice(service, tone_mp3, monkeypatch):
    song, pipe, ctx = _align_pipeline(service, tone_mp3, monkeypatch, "whisper")
    detail = pipe._step_align(ctx)
    words = [w["text"] for ln in service.db.lyrics(song["id"])["data"]["lines"]
             for w in ln["words"]]
    assert words == ["اب"]
    assert detail["dropped_unheard"] == [{"at": 1.0, "heard": 0.0}]
    assert any("could not be heard" in n for n in service.db.song(song["id"])["notices"])


def test_align_never_removes_lines_a_person_typed(service, tone_mp3, monkeypatch):
    song, pipe, ctx = _align_pipeline(service, tone_mp3, monkeypatch, "human")
    pipe._step_align(ctx)
    words = [w["text"] for ln in service.db.lyrics(song["id"])["data"]["lines"]
             for w in ln["words"]]
    assert words == ["اب", "تتت"]


def test_aligned_words_last_as_long_as_the_voice(service, tone_mp3, monkeypatch):
    import numpy as np

    song, pipe, ctx = _align_pipeline(service, tone_mp3, monkeypatch, "human")
    voice = np.concatenate([np.ones(16000), np.zeros(16000)]).astype(np.float32)
    monkeypatch.setattr(pipe, "_vocals16k", lambda ctx: voice)
    pipe._step_align(ctx)
    first = service.db.lyrics(song["id"])["data"]["lines"][0]
    assert abs(first["words"][-1]["end"] - 1.0) < 0.04  # the model hears it until 0.12 s


def test_align_keeps_lines_that_a_model_for_songs_would_not_write_down(
        service, tone_mp3, monkeypatch):
    song, pipe, ctx = _align_pipeline(service, tone_mp3, monkeypatch, "whisper")
    align.compute_emissions().transcribes = False
    assert pipe._step_align(ctx)["dropped_unheard"] == []
    assert len(service.db.lyrics(song["id"])["data"]["lines"]) == 2
