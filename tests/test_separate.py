import numpy as np
import pytest

from karaoke import separate as sp


def _mix(n=1000):
    rng = np.random.default_rng(0)
    return rng.standard_normal((n, 2)).astype(np.float32)


def test_auto_engine_follows_platform(monkeypatch):
    monkeypatch.setattr(sp, "is_apple_silicon", lambda: True)
    assert sp.resolve_engine("auto") == "demucs-mlx"
    monkeypatch.setattr(sp, "is_apple_silicon", lambda: False)
    assert sp.resolve_engine("auto") == "audio-separator"
    with pytest.raises(RuntimeError, match="Apple Silicon"):
        sp.resolve_engine("demucs-mlx")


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
    import sys
    import types

    monkeypatch.setitem(sys.modules, "demucs_mlx",
                        types.SimpleNamespace(Separator=_FakeMlxSeparator))
    monkeypatch.setattr(sp, "is_apple_silicon", lambda: True)
    monkeypatch.setattr(sp, "_cache", {})
    _FakeMlxSeparator.made.clear()
    mix = _mix()
    v, inst = sp.separate(mix, sp.SeparatorOptions(engine="auto", mlx_shifts=2))
    assert _FakeMlxSeparator.made == [{"model": "htdemucs_ft", "shifts": 2, "stem": "vocals"}]
    assert v.shape == mix.shape
    np.testing.assert_allclose(v, mix * 0.5, atol=1e-6)
    np.testing.assert_allclose(inst, mix * 0.5, atol=1e-6)
    sp.separate(mix, sp.SeparatorOptions(engine="auto", mlx_model="htdemucs"))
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
