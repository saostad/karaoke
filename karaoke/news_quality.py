"""Private pre-air checks for a freshly sourced Persian bulletin."""

from __future__ import annotations

import hashlib
import json
import logging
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

from . import georgia, persian_asr, radio, ravi, sports, weather_alerts
from .radio_checks import digest, write_json

log = logging.getLogger(__name__)
# Cache format and grading rules. Bump if the evidence required for reuse changes.
SCHEMA = 9
NAMES = (*georgia.VENUES.values(), "جورجیا", "آتلانتا", "اتنز", "دورنا")
EVENT_NAMES = (
    *georgia.COMICS.values(), *georgia.ARTISTS.values(), *georgia.OPPONENTS.values(),
    "آتلانتا یونایتد", "مرسدس بنز", "سالن فاکس", "تالار سمفونی", "ساوانا", "گِینزویل",
    "اِستِیت فارم", "هایکو", "باغ گیاه‌شناسی", "کمدی",
    "کریسمس", "سال نو", "اِستون مانتِن", "آکواریوم", "لَنیِر", "باغ‌وحش", "تعطیلات", "فندق‌شکن",
    *weather_alerts.WORDS,
)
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
        r"بعدازظهر|ظهر|صبح|بامداد|نیمهشب|(?<!\w)شب(?!\w)",
        words.replace("بعد از ظهر", "بعدازظهر").replace("نیمه شب", "نیمهشب").replace(
            "با مداد", "بامداد"),
    )
    fractions = {"ربع": "پانزده", "نیم": "سی"}
    times = [(h, fractions.get(m, m)) for h, m in TIME.findall(words)]
    return day, times, periods


DATES = {compact(said(n)): n for n in range(1, 32) for said in (radio.fa_ordinal, radio.fa_number)}
MONTHS = {compact(radio.fa_month(n)): n for n in range(1, 13)} | {"اوت": 8, "جولای": 7}


def _dates(days, months, gap: str) -> re.Pattern:
    either = ("|".join(sorted(names, key=len, reverse=True)) for names in (days, months))
    return re.compile(gap.format(*either))


WRITTEN_DATE = _dates(map(radio.fa_ordinal, range(1, 32)), map(radio.fa_month, range(1, 13)),
                      r"(?<!\S)({})\s+({})(?!\w)")
HEARD_DATE = _dates(DATES, MONTHS, "({})({})")


def same_dates(text: str, heard: str) -> bool:
    """Every date of the text was heard, however the recognizer spaces or writes the number."""
    found = {(DATES[day], MONTHS[month]) for day, month in HEARD_DATE.findall(compact(heard))}
    return found.issuperset((DATES[compact(day)], MONTHS[compact(month)])
                            for day, month in WRITTEN_DATE.findall(text))


def directions(text: str) -> list[str]:
    return re.findall(rf"(?<!\w)({'|'.join(weather_alerts.REGIONS)})(?!\w)", plain(text))


AMOUNT = re.compile("(منفی)?({})(درجه|درصد)".format("|".join(
    sorted((compact(radio.fa_number(n)) for n in range(200)), key=len, reverse=True))))


def forecast_words(text: str) -> tuple:
    """A comparison is wrong if one number, day or direction is."""
    text = re.sub(r"\d{3}", lambda m: radio.fa_number(int(m[0])) if m[0] < "200" else m[0], text)
    heard = compact(text)
    return AMOUNT.findall(heard), re.findall("سردتر|گرمتر|بیشتر|کمتر|امروز|فردا|دیروز|امشب", heard)


def match(a: str, b: str) -> float:
    return 100 * SequenceMatcher(None, a, b, autojunk=False).ratio()


def place_score(name: str, heard: str) -> float:
    # ASR can change word boundaries in transliterated names.
    width = len(name)
    return max(match(name, heard[i : i + width]) for i in range(max(1, len(heard) - width + 1)))


def vowel_conflict(text: str, heard: str, expected: list[str], actual: list[str]) -> bool:
    """Check individual marked words even if an unrelated word changed."""
    # Compact comparison equates "فار نهایت" with the unit, and G2P can
    # repeat the same mistake on both sides. Check the raw ASR evidence.
    if "فارنهایت" in plain(text).split():
        words = re.findall(r"[\wَُِْ]+", heard.replace("ي", "ی").replace("\u200c", ""))
        if not any(re.fullmatch("فارِ?نْ?هایْ?ت", word) for word in words):
            return True
    source = re.findall(r"[\w\u200cَُِّْ]+", text)
    # A two- or three-digit ASR token can stand for several words, including
    # the explicitly marked final nine. The quantity check still runs first.
    expanded = re.sub(r"\b\d{1,3}\b", lambda m: radio.fa_number(int(m[0]))
                      if int(m[0]) < 200 else m[0], heard)
    # Joined and split forms have the same period of day. Keep the written
    # vowel for a genuine conflict but align all three words to the script.
    if "بعد از ظهر" in plain(text):
        expanded = re.sub(r"(بَ?عْ?د)‌?از‌?(ظُ?هْ?ر)", r"\1 از \2", expanded)
    target = re.findall(r"[\w\u200cَُِّْ]+", expanded)
    aligns = SequenceMatcher(
        None, list(map(plain, source)), list(map(plain, target)), autojunk=False
    )
    matched = {i + k: j + k for i, j, n in aligns.get_matching_blocks() for k in range(n)}
    for i, word in enumerate(source):
        if i not in matched:
            if any(c in word for c in "َُِ"):
                return True
            continue
        j = matched[i]
        if (
            len(source) == len(expected)
            and len(target) == len(actual)
            and any(c in target[j] for c in "َُِ")
        ):
            a, b = expected[i], actual[j]
            if (
                a != b
                and len(a) == len(b)
                and all(x == y or (x in "aeo" and y in "aeo") for x, y in zip(a, b, strict=True))
            ):
                return True
    return False


GAME_PHRASES = ("مصاف", "بازیِ ", "بازی می‌کند", "بازی دارد", "بازی خانگی")
TEAM_NAMES = frozenset(map(plain, sports.TEAMS.values()))


def same_score(text: str, heard: str) -> bool:
    # Use the whole result, not a fuzzy sentence match or a prefix of a number.
    numbers = text.partition(sports.SCORE)[2].split("،")[0].split(" مساوی")[0]
    words = plain(heard)
    # Require the score to start right after the marker, including when
    # Dictate separates the ezafe, so "صد و دو" can't pass for "دو".
    expected = re.escape(plain(numbers))
    return (words.count(" بر ") == 1
            and bool(re.search(rf"نتیجه(?: ?ی)? {expected}(?!\w| و )", words)))


def compare(text: str, heard: str, expected: list[str], actual: list[str], s: Any) -> dict:
    if " شهرستان" in text:
        # A final b is written as p by the recognizer. No Georgia county is called Cop.
        heard = re.sub(r"(?<!\w)کاپ(?!\w)", "کاب", heard)
    # Dictate also writes the same Georgia city as اتینز. Restrict the
    # equivalence to the city in the script, never relax the global threshold.
    if "شهر اتنز" in plain(text):
        heard = re.sub(r"(?<!\w)ا[َِ]?ت[ِ]?ینز(?!\w)", "اتنز", heard)
    result = sports.SCORE in text
    if result:
        heard = re.sub(r"(?<!\d)\d{3}(?!\d)", lambda m: sports.number(int(m[0])), heard)
    a, b = compact(text), compact(heard)
    sound = match("".join(expected), "".join(actual))
    score = min(match(a, b), sound)
    # Use word boundaries so short names such as Ebi cannot match part of a word.
    words = " " + plain(text) + " "
    names = (*NAMES, *(k for k in EVENT_NAMES if f" {plain(k)} " in words))
    match_report = result or any(phrase in text for phrase in GAME_PHRASES)
    teams = [name for name in TEAM_NAMES if f" {name} " in words] if match_report else []
    names += tuple(teams)
    reason = ""
    if not expected or not actual or not b:
        reason = "unreadable"
    elif time_words(text) != time_words(heard):
        reason = "time"
    elif match_report and re.findall("امروز|فردا|دیشب|دیروز", a) != re.findall(
            "امروز|فردا|دیشب|دیروز", b):
        reason = "date"
    elif result and not same_score(text, heard):
        reason = "number"
    elif result and any((compact(name) in compact(plain(text).split(" بر ")[0])) !=
                        (compact(name) in compact(plain(heard).split(" بر ")[0]))
                        for name in teams):
        reason = "name"
    elif not same_dates(text, heard):
        reason = "date"
    elif AMOUNT.search(a) and forecast_words(text) != forecast_words(heard):
        reason = "number"
    elif directions(text) != directions(heard):
        reason = "name"
    elif any(
        compact(k) in a and place_score(compact(k), b) < s["radio_news_name_match"] for k in names
    ):
        reason = "name"
    elif any(w + " " + w not in plain(text) for w in re.findall(r"\b(\w+)\s+\1\b", plain(heard))):
        reason = "repeated"
    elif vowel_conflict(text, heard, expected, actual):
        reason = "vowel"
    elif score < s["radio_news_match"] or (text == heard and expected != actual):
        reason = "speech"
    return {"reason": reason, "score": round(score, 1), "heard": heard, "phones": expected}


def paused_introduction(station: str, hour: str) -> str:
    here = station + ("ست" if station.endswith("ا") else " است")
    return f"سلام، اینجا {here}. خبرهای ساعتِ {mark_hour(hour)} به وقتِ آتلانتا."


def variants(text: str, *, ravi_voice: bool = False) -> list[str]:
    options = _variants(text)
    if not ravi_voice:
        return options
    options = [ravi.reading(x) for x in options]
    first = options[0]
    if ravi.warning_parts(first):
        # Change the reading of the advice without joining it to the warning.
        options.append(first.replace("عبور نکنید!", "عُبور نَکنید."))
    else:
        options.append(first.replace(". ", "، "))
    options.append(first.replace("، ", " "))
    if first.endswith("."):
        options.append(first[:-1] + "!")
    return list(dict.fromkeys(options))


def _variants(text: str) -> list[str]:
    """Retry with different pauses, vowel marks or equivalent time wording."""
    if "درجهٔ فارنهایت است." in text:
        # Keep both numbers intact. A different sentence ending also gives
        # the voice another chance when it runs the unit into the verb.
        marked = text.replace("فارنهایت است.", "فارِنْهایْت خواهد بود.")
        fluent = marked.replace(" در آتلانتا حدود ", " در آتلانتا، حدود ")
        return list(dict.fromkeys((text, marked, fluent)))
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
    intro = re.fullmatch(r"سلام[.] از (.+?)، اخبار ساعت (.+?) به وقت آتلانتا رو می‌شنوید[.]", text)
    if intro:
        station, hour = intro.groups()
        paused = paused_introduction(station, hour)
        hour = mark_hour(hour)
        fluent = f"سلام. از {station}، اخبار ساعت، {hour} به وقت آتلانتا رو می‌شنوید."
    else:
        paused = re.sub(r"ساعتِ (نه|ده)\b", lambda m: "ساعتِ " + mark_hour(m[1]), paused)
        fluent = fluent.replace("بعدازظهر", "بعد از ظهر")
        # A comma after the hour splits e.g. پنجِ صبحِ یکشنبه on the retry.
        fluent = re.sub(
            r"ساعت (\w+)( و (?:ربع|نیم))?(ِ?)",
            lambda m: (
                "ساعت " + mark_hour(m[1])
                + {" و ربع": " و پانزده دقیقه", " و نیم": " و سی دقیقه", None: ""}[m[2]]
                + ("ٔ" if m[2] and m[3] else m[3])
            ),
            fluent,
        )
    return list(dict.fromkeys((text, paused, fluent)))


def mark_hour(hour: str) -> str:
    return re.sub(r"^(نه|ده)\b", lambda m: {"نه": "نُه", "ده": "دَه"}[m[1]], hour)


# Dictate exits with status 1 for this specific recording-level rejection as
# well as for service failures. Only its final diagnostic distinguishes them.
_PARTIAL = "error: AvazNevis missed part of the recording. Try a shorter phrase."


class Listener:
    """Dictate's AvazNevis CLI supplies Persian text and word times for the pause check."""

    def __init__(self, svc):
        self.svc = svc

    def read(self, wav: Path) -> dict:
        app = Path("/Applications/Dictate.app/Contents/MacOS/dictate")
        try:
            result = subprocess.run(
                [str(app) if app.is_file() else "dictate", "transcribe", "--avaznevis",
                 "--format", "json", str(wav)],
                capture_output=True, text=True, check=True,
                timeout=self.svc.settings["radio_voice_timeout"],
            )
            data = json.loads(result.stdout)
            if (data["engine"] == "avaznevis" and data["segments"] == []
                    and data["text"] == ""):
                log.warning("Dictate found no speech in this take", extra={"fallback": True})
                return {"text": "", "incomplete": True}
            words = [w for segment in data["segments"] for w in segment["words"]]
            if (data["engine"] != "avaznevis" or not words
                    or any(not (0 <= w["start"] <= w["end"] < float("inf")) for w in words)
                    or not isinstance(data["text"], str) or not data["text"].strip()):
                raise ValueError("invalid Dictate transcript")
            gap = max((b["start"] - a["end"] for a, b in zip(words, words[1:], strict=False)),
                      default=0)
            return {"text": data["text"], "gap_ms": round(gap * 1000), "incomplete": False}
        except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError,
                OverflowError) as exc:
            if (isinstance(exc, subprocess.CalledProcessError) and exc.returncode == 1
                    and (exc.stderr or "").rstrip().rpartition("\n")[2] == _PARTIAL):
                log.warning("Dictate missed part of this take", extra={"fallback": True})
                return {"text": "", "incomplete": True}
            log.error("Dictate Persian review failed", extra={
                "cause": type(exc).__name__, "exit_code": getattr(exc, "returncode", None),
            })
            raise radio.VoiceError("Check Dictate and its AvazNevis Persian model.") from exc

    def close(self):
        """Dictate owns the model lifetime. No worker is held between requests."""


def inspect_audio(
    text: str, sound: np.ndarray, rate: int, p: radio.Presenter, revision: str, listener: Listener
) -> dict:
    """Compare an independent acoustic reading with the intended pronunciation."""
    s = p.svc.settings
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "line.wav"
        sf.write(wav, sound, rate)
        transcript = listener.read(wav)
    heard = " ".join(transcript["text"].split())
    if not heard or transcript["incomplete"]:
        return {"reason": "unreadable", "score": 0, "heard": "", "incomplete": True}
    engine = Path("/Applications/Smart Voices.app/Contents/MacOS/smart-voices")
    if not engine.is_file():
        raise radio.VoiceError("Install Smart Voices on the radio computer.")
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
            SCHEMA, ravi.context_enabled(s),
            *([s["radio_voice_fa"], s["radio_ravi_pitch_hz"], s["radio_ravi_pitch_ms"],
               s["radio_ravi_periodicity"], s["radio_ravi_voiced"]]
              if s["radio_voice_fa"] == "pokka-ravi" else []),
            s["radio_news_match"],
            s["radio_news_name_match"],
            persian_asr.profile(s),
            s["radio_news_gap_ms"],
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
        self.advice_pause = self.s["radio_news_advice_pause"]
        self.listener = Listener(p.svc)
        detail.update(
            review=[], checks=[], recognition="Dictate · " + persian_asr.label(self.s),
            revision=self.revision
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
        if (self.context != self.identity() or self.p.revision(self.s)[0] != self.revision
                or self.s["radio_news_advice_pause"] != self.advice_pause):
            raise radio.VoiceError("Voice or validation settings changed. Preparing news again.")
        self.detail["checked"] = policy(self.s)

    def take(self, text: str) -> tuple[np.ndarray, int] | None:
        from . import bulletins

        identity = [text, self.context, self.revision]
        if sports.SCORE in text or any(phrase in text for phrase in GAME_PHRASES):
            identity.append("sports-review-v1")
        if self.s["radio_voice_fa"] == "pokka-ravi" and ravi.warning_parts(text):
            identity.append(self.advice_pause)
        key = digest(identity)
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

        is_ravi = self.s["radio_voice_fa"] == "pokka-ravi"
        scripts = variants(text, ravi_voice=is_ravi)[: self.s["radio_news_attempts"]]
        for script in scripts:
            try:
                sound, rate = bulletins.speak(self.p, script)
            except radio.SynthesisFailed:
                if self.s["radio_voice_fa"] != "pokka-ravi" or script == scripts[-1]:
                    raise
                log.error("Ravi synthesis failed, reviewing an alternate reading",
                          extra={"recording": key, "fallback": True})
                self.detail["review"].append({"text": script, "reason": "unreadable"})
                continue
            except radio.Refused:
                log.error("News voice refused a line", extra={"recording": key, "fallback": True})
                self.detail["review"].append({"text": script, "reason": "unreadable"})
                continue
            report = inspect_audio(script, sound, rate, self.p, self.revision, self.listener)
            if report.get("incomplete"):
                message = "Dictate could not transcribe a full take. That recording was withheld."
                if message not in self.detail.get("notices", []):
                    bulletins.notice(self.detail, message)
            if is_ravi and not report["reason"]:
                pitch = ravi.sustained_pitch(sound, rate, self.s)
                report["peak_median_hz"] = pitch
                if pitch > self.s["radio_ravi_pitch_hz"]:
                    report["reason"] = "pitch"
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
                        model="Dictate · " + persian_asr.label(self.s),
                        recognizer=persian_asr.profile(self.s),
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
