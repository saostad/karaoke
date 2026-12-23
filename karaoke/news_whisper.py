"""One blind transcription in the local Apple AI runtime. No downloads or playback."""

import json
import sys

import mlx_whisper
from huggingface_hub import snapshot_download


def main():
    path, model, vocabulary = sys.argv[1:]
    folder = snapshot_download(model, local_files_only=True)
    result = mlx_whisper.transcribe(
        path,
        path_or_hf_repo=folder,
        language="fa",
        initial_prompt=vocabulary,
        word_timestamps=True,
        temperature=0.0,
        verbose=None,
    )
    words = [w for s in result["segments"] for w in s["words"]]
    gap = max((b["start"] - a["end"] for a, b in zip(words, words[1:], strict=False)), default=0)
    print(json.dumps({"text": result["text"] if words else "", "gap_ms": round(gap * 1000)}))


if __name__ == "__main__":
    main()
