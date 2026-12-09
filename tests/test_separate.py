import sys
import types
from pathlib import Path

import numpy as np
import pytest

from karaoke import separate as sp


def _mix(n=1000):
    rng = np.random.default_rng(0)
    return rng.standard_normal((n, 2)).astype(np.float32)


def test_auto_engine_follows_platform(monkeypatch):
    monkeypatch.setattr(sp, "is_apple_silicon", lambda: True)
    assert sp.resolve_engine("auto") == "roformer-mlx"
    monkeypatch.setattr(sp, "is_apple_silicon", lambda: False)
    assert sp.resolve_engine("auto") == "audio-separator"
    for engine in ("demucs-mlx", "roformer-mlx"):
        with pytest.raises(RuntimeError, match="Apple Silicon"):
            sp.resolve_engine(engine)


def test_single_vocal_stem_gives_mix_minus_vocals():
    mix = _mix()
    vocals = mix * 0.25
    v, inst = sp._split_stems(mix, {"vocals": vocals}, "m")
    np.testing.assert_allclose(v + inst, mix, atol=1e-6)


def test_four_stems_sum_non_vocal_stems():
    mix = _mix()
    stems = {"Vocals": mix * 0.1, "Drums": mix * 0.2, "Bass": mix * 0.3, "Other": mix * 0.4}
    _, inst = sp._split_stems(mix, stems, "m")
    np.testing.assert_allclose(inst, mix * 0.9, atol=1e-5)


def test_missing_vocals_stem_is_an_error():
    with pytest.raises(RuntimeError, match="no vocals stem"):
        sp._split_stems(_mix(), {"Drums": _mix()}, "m")


class _FakeMlxSeparator:
    """Mimics demucs_mlx.Separator: (channels, time) in, {stem: (channels, time)} out."""

    samplerate = 44100
    made: list[dict] = []

    def __init__(self, model, shifts, stem):
        if stem is not None and model != "htdemucs_ft":  # the real API rejects this too
            raise ValueError("Single-stem acceleration only supports htdemucs_ft")
        _FakeMlxSeparator.made.append({"model": model, "shifts": shifts, "stem": stem})

    def separate_tensor(self, wav):
        assert wav.shape[0] == 2, "demucs-mlx expects channels first"
        return wav, {"vocals": wav * 0.5}


def test_demucs_mlx_engine_uses_settings_and_transposes(monkeypatch):
    monkeypatch.setitem(sys.modules, "demucs_mlx",
                        types.SimpleNamespace(Separator=_FakeMlxSeparator))
    monkeypatch.setattr(sp, "is_apple_silicon", lambda: True)
    monkeypatch.setattr(sp, "_cache", {})
    _FakeMlxSeparator.made.clear()
    mix = _mix()
    v, inst = sp.separate(mix, sp.SeparatorOptions(engine="demucs-mlx", mlx_shifts=2))
    assert _FakeMlxSeparator.made == [{"model": "htdemucs_ft", "shifts": 2, "stem": "vocals"}]
    assert v.shape == mix.shape
    np.testing.assert_allclose(v, mix * 0.5, atol=1e-6)
    np.testing.assert_allclose(inst, mix * 0.5, atol=1e-6)
    sp.separate(mix, sp.SeparatorOptions(engine="demucs-mlx", mlx_model="htdemucs"))
    assert _FakeMlxSeparator.made[-1] == {"model": "htdemucs", "shifts": 1, "stem": None}


def test_auto_model_is_bs_roformer_on_a_gpu_and_htdemucs_on_cpu(monkeypatch):
    import torch

    from karaoke import separate

    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    assert separate.resolve_uvr_model("auto") == separate.GPU_MODEL
    monkeypatch.setattr(torch.cuda, "is_available", lambda: False)
    assert separate.resolve_uvr_model("auto") == "htdemucs.yaml"
    assert separate.resolve_uvr_model("Kim_Vocal_2.onnx") == "Kim_Vocal_2.onnx"  # as chosen
    opts = separate.SeparatorOptions(engine="audio-separator")
    assert separate.model_label(opts) == "audio-separator:htdemucs.yaml"  # provenance


class _FakeRoformer:
    """Mimics mlx_audio_separator.core.Separator: a model file in model_file_dir that stays
    there when its download was cut off, and stems as (channels, time)."""

    broken = False

    def __init__(self, model_file_dir, **_options):
        self.folder = Path(model_file_dir)
        self.folder.mkdir(parents=True, exist_ok=True)

    def load_model(self, name):
        (self.folder / name).write_bytes(b"part" if self.broken else b"model")
        if self.broken:
            raise RuntimeError("PytorchStreamReader failed reading zip archive")
        self.model_instance = self

    def _demix_mlx(self, mix):
        assert mix.shape[0] == 2 and mix.dtype == np.float32
        assert np.abs(mix).max() <= 0.91  # louder input is clipped or rescaled by the package
        return {"Vocals": mix * 0.25}


@pytest.fixture
def roformer(monkeypatch, data_dir):
    core = types.SimpleNamespace(Separator=_FakeRoformer)
    monkeypatch.setitem(sys.modules, "mlx_audio_separator", types.SimpleNamespace(core=core))
    monkeypatch.setitem(sys.modules, "mlx_audio_separator.core", core)
    monkeypatch.setattr(sp, "is_apple_silicon", lambda: True)
    monkeypatch.setattr(sp, "_cache", {})
    return data_dir / "models" / "separator-mlx"


def test_roformer_gives_voice_and_music_that_add_up_to_the_song(roformer):
    mix = _mix() * 2  # loud: peaks far above 1
    v, inst = sp.separate(mix, sp.SeparatorOptions())
    np.testing.assert_allclose(v, mix * 0.25, atol=1e-5)
    np.testing.assert_allclose(v + inst, mix, atol=1e-5)
    assert sp.model_label(sp.SeparatorOptions()).startswith("roformer-mlx:model_bs_roformer")


def test_a_model_download_that_was_cut_off_is_started_again(roformer, monkeypatch):
    monkeypatch.setattr(_FakeRoformer, "broken", True)
    with pytest.raises(sp.ModelError, match="internet connection"):
        sp.separate(_mix(), sp.SeparatorOptions())
    assert not list(roformer.iterdir())
    monkeypatch.setattr(_FakeRoformer, "broken", False)
    sp.separate(_mix(), sp.SeparatorOptions())
