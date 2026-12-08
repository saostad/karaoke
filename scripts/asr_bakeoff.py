"""Compare Persian ASR models on the same isolated-vocal passages of one song.

usage: uv run python scripts/asr_bakeoff.py ~/Karaoke/songs/<id>/vocals16k.wav <model> [<model> ...]
models: cohere:<hf id> | buzz | whisper
"""

import json
import sys
import time

import numpy as np
import soundfile as sf
import torch

from karaoke.vocals import split_long, vocal_regions

SR = 16000
torch.set_num_threads(8)


def chunks_of(audio):
    return split_long(audio, SR, vocal_regions(audio, SR, 0.1, 1.5), 28)


def run_cohere(model_id, audio, chunks):
    from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor

    proc = AutoProcessor.from_pretrained(model_id)
    model = AutoModelForSpeechSeq2Seq.from_pretrained(model_id, dtype=torch.float32).eval()
    out = []
    for a, b in chunks:
        piece = audio[int(a * SR):int(b * SR)]
        t = time.time()
        inputs = proc.apply_transcription_request(piece, language="fa").to(model.device,
                                                                             dtype=model.dtype)
        with torch.inference_mode():
            gen = model.generate(**inputs, max_new_tokens=384, return_alignment_logits=True)
        text = proc.decode(gen.sequences, skip_special_tokens=True)
        ts = proc.align_word_timestamps(text, gen.alignment_logits, inputs["attention_mask"],
                                        language="fa")
        words = [(c["text"], round(a + c["timestamp"][0], 2), round(a + c["timestamp"][1], 2))
                 for r in ts for c in r["chunks"]]
        out.append({"start": a, "end": b, "text": " ".join(text), "words": words,
                    "secs": round(time.time() - t, 1),
                    "align_error": [r["alignment_error"] for r in ts if r["alignment_error"]]})
    return out


def run_buzz(audio, chunks):
    from transformers import WhisperForConditionalGeneration, WhisperProcessor

    proc = WhisperProcessor.from_pretrained("BuzzASR/persian")
    model = WhisperForConditionalGeneration.from_pretrained("BuzzASR/persian",
                                                            dtype=torch.float32).eval()
    out = []
    for a, b in chunks:
        piece = audio[int(a * SR):int(b * SR)]
        t = time.time()
        feats = proc(piece, sampling_rate=SR, return_tensors="pt").input_features
        with torch.inference_mode():
            ids = model.generate(feats, num_beams=1, no_repeat_ngram_size=3,
                                 repetition_penalty=1.2)
        text = proc.batch_decode(ids, skip_special_tokens=True)[0]
        out.append({"start": a, "end": b, "text": text, "secs": round(time.time() - t, 1)})
    return out


def main():
    audio, sr = sf.read(sys.argv[1], dtype="float32")
    assert sr == SR
    chunks = chunks_of(audio)
    results = {}
    for name in sys.argv[2:]:
        t = time.time()
        if name.startswith("cohere:"):
            res = run_cohere(name.split(":", 1)[1], audio, chunks)
        elif name == "buzz":
            res = run_buzz(audio, chunks)
        else:
            raise SystemExit(f"unknown model {name}")
        results[name] = {"total_secs": round(time.time() - t, 1), "chunks": res}
        print(f"\n===== {name}  ({results[name]['total_secs']} s)", flush=True)
        for c in res:
            print(f"[{c['start']:6.1f}-{c['end']:6.1f}] {c['text']}", flush=True)
    json.dump(results, open(sys.argv[1] + ".bakeoff.json", "w"), ensure_ascii=False, indent=1,
              default=float)


if __name__ == "__main__":
    np.set_printoptions(precision=2)
    main()
