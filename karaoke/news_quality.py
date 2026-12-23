"""Private pre-air checks for a freshly sourced Persian bulletin."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
import tempfile
import time
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

from . import georgia, radio
from .radio_checks import digest, write_json

log = logging.getLogger(__name__)
# Cache format and grading rules. Bump if the evidence required for reuse changes.
SCHEMA = 1
NAMES = (*georgia.VENUES.values(), "جورجیا", "آتلانتا", "اتنز", "دورنا")
TIME = re.compile(
    r"ساعت\s+("
    + "|".join(map(radio.fa_number, range(12, 0, -1)))
    + r")(?!\w)(?:\s+و\s+(نیم|ربع|"
    + "|".join(sorted(map(radio.fa_number, range(1, 60)), key=len, reverse=True))
    + r")(?!\w))?"
)


def plain(text: str) -> str:
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.translate(str.maketrans("يكىؤ", "یکیو")).replace("\u200c", "")
    text = re.sub(r"\d+", lambda m: radio.fa_number(int(m[0])) if len(m[0]) <= 2 else m[0], text)
    return " ".join(re.findall(r"\w+", text))


def compact(text: str) -> str:
    return plain(text).replace(" ", "")


def time_words(text: str) -> tuple:
    words = plain(text)
    together = words.replace(" ", "")
    days = sorted(map(compact, georgia.DAYS), key=len, reverse=True)
    day = re.findall("|".join(days), together)
    periods = re.findall(
        r"بعدازظهر|ظهر|صبح|(?<!\w)شب(?!\w)", words.replace("بعد از ظهر", "بعدازظهر")
    )
    fractions = {"ربع": "پانزده", "نیم": "سی"}
    times = [(h, fractions.get(m, m)) for h, m in TIME.findall(words)]
    return day, times, periods


def match(a: str, b: str) -> float:
    return 100 * SequenceMatcher(None, a, b, autojunk=False).ratio()


def place_score(name: str, heard: str) -> float:
    # ASR can change word boundaries in transliterated names.
    width = len(name)
    return max(match(name, heard[i : i + width]) for i in range(max(1, len(heard) - width + 1)))


def compare(text: str, heard: str, expected: list[str], actual: list[str], s: Any) -> dict:
    a, b = compact(text), compact(heard)
    sound = match("".join(expected), "".join(actual))
    score = min(match(a, b), sound)
    reason = ""
    if not expected or not actual or not b:
        reason = "unreadable"
    elif time_words(text) != time_words(heard):
        reason = "time"
    elif any(
        compact(k) in a and place_score(compact(k), b) < s["radio_news_name_match"] for k in NAMES
    ):
        reason = "name"
    elif any(w + " " + w not in plain(text) for w in re.findall(r"\b(\w+)\s+\1\b", plain(heard))):
        reason = "repeated"
    elif score < s["radio_news_match"] or (text == heard and expected != actual):
        reason = "speech"
    return {"reason": reason, "score": round(score, 1), "heard": heard, "phones": expected}


def variants(text: str) -> list[str]:
    """Retry with different pauses, vowel marks or equivalent time wording."""
    marked = (
        text.replace("پارک ایالتی ", "پارکِ ایالتیِ ")
        .replace("دانشگاه جورجیا", "دانشگاهِ جورجیا")
        .replace("برنامهٔ ", "برنامه‌ی ")
        .replace("میزبان برنامه", "میزبانِ برنامه")
    )
    paused = (
        marked.replace(" میزبان", "، میزبان")
        .replace(" به وقت", "، به وقت")
        .replace("ساعت ", "ساعتِ ")
    )
    fluent = marked.replace("،", "").replace("سلام. از ", "سلام، از ")
    intro = re.fullmatch(
        r"سلام[.] از (.+?)، اخبار ساعت (.+?) به وقت آتلانتا رو می‌شنوید[.]", text
    )
    if intro:
        station, hour = intro.groups()
        hour = mark_hour(hour)
        here = station + ("ست" if station.endswith("ا") else " است")
        paused = f"سلام، اینجا {here}. خبرهای ساعت، {hour}، به وقت آتلانتا."
        fluent = f"سلام. از {station}، اخبار ساعت، {hour} به وقت آتلانتا رو می‌شنوید."
    else:
        paused = re.sub(r"ساعتِ (نه|ده)\b", lambda m: "ساعت، " + mark_hour(m[1]), paused)
        fluent = fluent.replace("بعدازظهر", "بعد از ظهر")
        fluent = re.sub(
            r"ساعت (\w+)( و (?:ربع|نیم))?\b",
            lambda m: "ساعت، " + mark_hour(m[1])
            + {" و ربع": " و پانزده دقیقه", " و نیم": " و سی دقیقه", None: ""}[m[2]] + "،",
            fluent,
        )
    return list(dict.fromkeys((text, paused, fluent)))


def mark_hour(hour: str) -> str:
    return re.sub(r"^(نه|ده)\b", lambda m: {"نه": "نُه", "ده": "دَه"}[m[1]], hour)


def inspect_audio(
    text: str, sound: np.ndarray, rate: int, p: radio.Presenter, revision: str
) -> dict:
    """Whisper hears no reference prompt. Compare two independent readings."""
    from .media import ffmpeg_exe

    svc, s = p.svc, p.svc.settings
    python = svc.root / "runtime" / "ai-apple" / "bin" / "python"
    engine = Path("/Applications/Smart Voices.app/Contents/MacOS/smart-voices")
    if not python.is_file() or not engine.is_file():
        raise radio.VoiceError("Install Smart Voices and Karaoke's Apple AI components.")
    env = dict(
        os.environ,
        HF_HUB_OFFLINE="1",
        PATH=os.path.dirname(ffmpeg_exe()) + os.pathsep + os.environ.get("PATH", ""),
    )
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "line.wav"
        sf.write(wav, sound, rate)
        result = subprocess.run(
            [
                python,
                Path(__file__).with_name("news_whisper.py"),
                wav,
                s["asr_model_mlx"],
                s["radio_news_vocabulary"],
            ],
            env=env,
            text=True,
            capture_output=True,
            check=True,
            timeout=s["radio_voice_timeout"],
        )
        transcript = json.loads(result.stdout)
    heard = " ".join(transcript["text"].split())
    if not heard:
        return {"reason": "unreadable", "score": 0, "heard": ""}
    info = subprocess.run(
        [engine, "persian-phones", "--radio"],
        input=f"{text}\n{heard}\n",
        text=True,
        capture_output=True,
        check=True,
        timeout=s["radio_voice_timeout"],
    )
    target, recognized = map(json.loads, info.stdout.splitlines())
    if target["revision"] != revision or recognized["revision"] != revision:
        raise radio.VoiceError(
            "Smart Voices changed. Retrying news with one pronunciation version."
        )
    review = compare(text, heard, target["phones"], recognized["phones"], s)
    if transcript["gap_ms"] > s["radio_news_gap_ms"]:
        review["reason"] = "pause"
    return review


def policy(s: Any) -> str:
    return digest(
        [
            SCHEMA,
            s["radio_news_match"],
            s["radio_news_name_match"],
            s["radio_news_vocabulary"],
            s["radio_news_gap_ms"],
            s["asr_model_mlx"],
        ]
    )


def usable(row: Any, s: Any) -> bool:
    if not s["radio_news_review"]:
        return True
    return json.loads(row["detail"]).get("checked") == policy(s)


class Reviewer:
    """Use only recordings whose text, voice and quality evidence still match."""

    def __init__(self, p: radio.Presenter, detail: dict):
        self.p, self.detail = p, detail
        self.s = p.svc.settings
        self.folder = p.svc.radio_dir / "checks" / "news"
        self.folder.mkdir(parents=True, exist_ok=True)
        cutoff = time.time() - self.s["radio_news_history"] * 86400
        for path in self.folder.iterdir():
            if re.fullmatch(r"[0-9a-f]{64}\.(flac|mp3|json)", path.name) and (
                path.is_file() and path.stat().st_mtime < cutoff
            ):
                path.unlink()
        self.revision = p.revision(self.s)[0]
        self.context = self.identity()
        detail.update(
            review=[], checks=[], recognition=self.s["asr_model_mlx"], revision=self.revision
        )

    def identity(self):
        return (
            policy(self.s),
            self.s["radio_voice_fa"],
            self.s["radio_speed"],
            self.s["radio_voice_url"],
            radio.presenter_mix(self.s),
        )

    def finish(self):
        if self.context != self.identity() or self.p.revision(self.s)[0] != self.revision:
            raise radio.VoiceError("Voice or validation settings changed. Preparing news again.")
        self.detail["checked"] = policy(self.s)

    def take(self, text: str) -> tuple[np.ndarray, int] | None:
        from . import bulletins

        key = digest([text, self.context, self.revision])
        audio = self.folder / (key + ".flac")
        receipt = self.folder / (key + ".json")
        if receipt.is_file():
            evidence = json.loads(receipt.read_text("utf-8"))
            if (
                evidence["key"] != key
                or evidence["reason"]
                or not audio.is_file()
                or hashlib.sha256(audio.read_bytes()).hexdigest() != evidence["sha256"]
            ):
                log.error("Damaged news recording", extra={"recording": key})
                receipt.unlink()
                raise radio.VoiceError("A saved news recording failed verification. Retrying.")
            audio.touch()
            receipt.touch()
            self.detail["checks"].append({"key": key, "cached": True, "score": evidence["score"]})
            return sf.read(audio, dtype="float32")

        for script in variants(text)[: self.s["radio_news_attempts"]]:
            try:
                sound, rate = bulletins.speak(self.p, script)
            except radio.Refused:
                log.error("News voice refused a line", extra={"recording": key, "fallback": True})
                self.detail["review"].append({"text": script, "reason": "unreadable"})
                continue
            report = inspect_audio(script, sound, rate, self.p, self.revision)
            if not report["reason"]:
                tmp = audio.with_suffix(".part")
                sf.write(tmp, sound, rate, format="FLAC", subtype="PCM_24")
                tmp.replace(audio)
                write_json(
                    receipt,
                    dict(
                        report,
                        key=key,
                        script=script,
                        text=text,
                        revision=self.revision,
                        voice=self.s["radio_voice_fa"],
                        model=self.s["asr_model_mlx"],
                        sha256=hashlib.sha256(audio.read_bytes()).hexdigest(),
                    ),
                )
                self.detail["checks"].append(
                    {"key": key, "cached": False, "score": report["score"]}
                )
                return sf.read(audio, dtype="float32")
            name = digest([key, script, report]) + ".mp3"
            radio.save(sound, rate, self.folder / name)
            self.detail["review"].append({"text": script, "preview": name, **report})
            log.warning(
                "Rejected news audio, trying another reading or story",
                extra={"fallback": True, "reason": report["reason"], "recording": key},
            )
        return None
