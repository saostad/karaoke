"""Local Persian speech references. Rehearse with python -m karaoke.radio_checks."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

from . import radio
from .media import MediaError

log = logging.getLogger(__name__)
Voice = Callable[[radio.Line, Any], bytes]
Audio = tuple[np.ndarray, int]


def cases(s: Any) -> dict[str, radio.Line]:
    """Use the current scripts, name dictionary, artist hints and intro pace."""
    lines = radio.general("fa", s)
    result = {part: radio.Line("fa", text) for part, text in lines["hello"].items()}
    for i, text in enumerate(lines.get("ident", [])):
        result[f"station-{i+1}"] = radio.Line("fa", text)
    result["opening"] = replace(radio.opening("fa", s), opening=False)
    result["georgia"] = radio.Line("fa", "از آتلانتا، خبرهای امروز جورجیا رو می‌شنوید.")
    for i, text in enumerate(s["radio_check_phrases"].splitlines()):
        if text.strip():
            result[f"extra-{i+1}"] = radio.Line("fa", text.strip())
    names = radio.persian_names(s)
    if s["radio_language"] == radio.ENGLISH:
        s = s.all() | {"radio_language": radio.PERSIAN}
    # Fixed fixture IDs select the same introduction variants as the on-air songs.
    samples = [("ebi", "5", "پیچک", "ابی"), ("siavash", "2", "نقاب", "سیاوش قمیشی")]
    if s["radio_voice_fa"] == "pokka-ravi":
        samples.append(("moein", "5", "رویا", "Moein"))
    for label, sid, title, artist in samples:
        song = {"id": sid, "title": title, "artist": artist}
        intro = radio.song_lines(song, "fa", s, names).get("next")
        if not intro or intro.lang != "fa":
            raise radio.VoiceError(f"Check Persian radio language and artist settings ({label}).")
        result[label] = intro
    return result


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


@dataclass
class Review:
    readings: dict[str, dict[str, Any]]
    audio: dict[radio.Line, Audio]
    lines: dict[str, radio.Line]

    @property
    def digest(self) -> str:
        return digest(self.readings)


def rehearse(s: Any, voice: Voice) -> Review:
    readings, audio = {}, {}
    lines = cases(s)
    for label, line in lines.items():
        try:
            raw, rate = sf.read(io.BytesIO(voice(line, s)), dtype="float32")
            if not np.isfinite(raw).all():
                raise ValueError("Non-finite speech")
            sound = radio.levelled(raw, rate)
        except (radio.Refused, sf.LibsndfileError, ValueError, OSError) as exc:
            log.error("Invalid speech sample", extra={"case": label, "cause": type(exc).__name__})
            raise radio.VoiceError(f"Check the Persian voice sample ({label}).") from exc
        audio[line] = sound, rate
        # Compare decoded PCM, independent of WAV headers, before the bed and mix.
        readings[label] = {"text": line.text, "artist": line.artist, "voice": s["radio_voice_fa"],
                           "speed": line.speed or s["radio_speed"], "rate": rate,
                           "pcm": hashlib.sha256(raw.astype("<f4").tobytes()).hexdigest()}
    return Review(readings, audio, lines)


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def approve(folder: Path, review: Review, expected: str) -> None:
    if review.digest != expected:
        raise radio.VoiceError("Samples changed. Review the new MP3s before approval.")
    write_json(folder / "checks" / "approved.json", review.readings)


def preview(folder: Path, review: Review) -> Path:
    """Keep rehearsal audio private, outside the manifest and the MP3 cleanup."""
    output = folder / "checks" / review.digest
    for label, line in review.lines.items():
        path = output / f"{label}.mp3"
        if not path.is_file():
            sound, rate = review.audio[line]
            radio.save(sound, rate, path)
    if not (output / "readings.json").is_file():
        write_json(output / "readings.json", review.readings)
    return output


class Guard:
    """Recheck once per engine, request settings, script or reference change."""

    def __init__(self) -> None:
        self.key: tuple[Any, ...] | None = None
        self.hold: tuple[tuple[Any, ...], str] | None = None
        self.audio: dict[radio.Line, Audio] = {}

    def check(self, folder: Path, s: Any, revision: str, voice: Voice, *, persian: bool) -> None:
        if not s["radio_check_readings"] or not persian:
            self.key, self.audio, self.hold = None, {}, None
            return
        try:
            approved = json.loads((folder / "checks" / "approved.json").read_text("utf-8"))
            if not isinstance(approved, dict) or not approved:
                raise ValueError("Empty references")
        except (OSError, ValueError) as exc:
            log.error("Persian speech references unavailable", extra={"cause": type(exc).__name__})
            raise radio.VoiceError("Review Persian samples with python -m karaoke.radio_checks "
                                   "on the server.") from exc
        key = (revision, voice, s["radio_voice_url"], s["radio_voice_fa"], s["radio_speed"],
               s["radio_dorna_echo"], s["radio_ravi_context"], cases(s), digest(approved))
        if self.key == key:
            return
        # A nondeterministic voice must not keep trying until it happens to pass.
        if self.hold and self.hold[0] == key:
            raise radio.VoiceError(self.hold[1])
        self.key, self.audio, self.hold = None, {}, None
        review = rehearse(s, voice)
        changed = sorted(k for k in approved.keys() | review.readings.keys()
                         if approved.get(k) != review.readings.get(k))
        if changed:
            try:
                preview(folder, review)
            except (OSError, MediaError, sf.LibsndfileError) as exc:
                log.error("Cannot save Persian rehearsal", extra={"cause": type(exc).__name__})
                raise radio.VoiceError("Check the radio folder and MP3 encoder.") from exc
            message = (f"Persian speech changed ({', '.join(changed)}). "
                       f"Review server MP3s in radio/checks/{review.digest[:12]}…")
            self.hold = key, message
            raise radio.VoiceError(message)
        self.key, self.audio = key, review.audio


def main() -> None:
    from .config import Settings, data_dir

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--approve", metavar="DIGEST", help="Approve only the reviewed samples")
    args = parser.parse_args()
    folder = data_dir() / "radio"
    try:
        s = Settings()
        if s.load_warnings:
            raise radio.VoiceError("Resolve the radio settings warnings before rehearsal.")
        review = rehearse(s, radio.speak)
        if args.approve:
            approve(folder, review, args.approve)
            print("Approved", review.digest)
            return
        output = preview(folder, review)
        print("Review the MP3s in", output)
        print("To accept this exact set, run python -m karaoke.radio_checks --approve",
              review.digest)
    except (OSError, radio.VoiceError, MediaError, sf.LibsndfileError) as exc:
        log.error("Persian radio rehearsal failed", extra={"cause": type(exc).__name__})
        raise SystemExit(str(exc) if isinstance(exc, radio.VoiceError)
                         else "Check the radio folder and audio encoder.") from exc


if __name__ == "__main__":
    main()
