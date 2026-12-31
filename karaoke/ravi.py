"""Spoken forms and acoustic checks for Dorna's local Pokka Ravi narrator."""

from __future__ import annotations

import re
from typing import Any

import numpy as np

# Only mark the number within a clock, a duration or a measurement. A global
# spelling change would turn Persian "no" into "nine".
_HOURS = r"(?:یک|دو|سه|چهار|پنج|شش|هفت|هشت|نه|نُه|ده|دَه|یازده|دوازده)"
_CLOCK = re.compile(rf"(?<!\w)ساعت[ِ،]? (?={_HOURS}(?!\w))")
_UNITS = re.compile(r"(?<!\w)نُ?ه(?= (?:درجه|درصد|دقیقه)(?!\w))")


def context_enabled(s: Any) -> bool:
    return s["radio_voice_fa"] == "pokka-ravi" and s["radio_ravi_context"]


def radio_prompt(written: str) -> str:
    """Keep the announcer's lead-in connected to the day and protect names ending in h."""
    written = re.sub(r"(امیدوارم|اگه)، (امشب|امروز)", r"\1 \2", written)
    if written in {"هوا ابری است.", "هوا بارانی است.", "هوا برفی است."}:
        return "الان " + written
    if written == "چیزی نمونده به نُه و ربع.":
        return "تا ساعتِ نُه و ربع، چند دقیقه مونده."
    if written.startswith("چهارشنبه‌سوری مبارک. زردیِ من از تو"):
        return (written.replace("مبارک.", "مبارک!", 1).replace("سرخی تو", "سرخیِ تو")
                .replace("خوش بگذره. مواظب", "خوش بگذره، مواظب"))
    if re.fullmatch(r"چیزی نمونده به \S+ و ربع\.", written):
        return written.replace("چیزی نمونده به ", "چیزی نمونده به ساعتِ ", 1)
    return (written.replace("روزبه‌ی ", "روزبهِ ")
            .replace("عصر شما بخیر", "عَصرِ شما بخیر")
            .replace("ظهر خوبی براتون", "ظُهرِ خوبی براتون"))


def warning_parts(text: str) -> tuple[str, str] | None:
    """The full stop before a weather warning's safety instruction is mandatory."""
    head, dot, advice = text.partition(". ")
    if (dot and advice.strip() and ("هشدار " in head or "هشدارِ " in head)
            and head.endswith(("صادر شده", "برقرار است"))):
        return head + ".", advice.strip()
    return None


def reading(text: str) -> str:
    """Bind the hour to ساعت and preserve sentence endings in warnings."""
    text = _CLOCK.sub("ساعتِ ", text)
    text = text.replace("ساعتِ دوِ ", "ساعتِ دو ").replace("بعدازظهر", "بعد از ظهر")
    # Mark the first vowel of the daypart so دو does not pick up an extra glide.
    text = text.replace("ساعتِ دو بعد از ظهر", "ساعتِ دو بَعد از ظهر")
    text = re.sub(r"ساعتِ نه(?!\w)", "ساعتِ نُه", text)
    text = re.sub(r"ساعتِ ده(?!\w)", "ساعتِ دَه", text)
    text = re.sub(r"(?<!\w)نه(?= و (?:نیم|ربع)\b)", "نُه", text)
    text = _UNITS.sub("نُهْ", text)
    text = re.sub(r"(بیشینه|کمینه|درجه)ٔ ", r"\1‌ی ", text)
    text = text.replace("دمای آتلانتا، ", "دمای آتلانتا ")
    text = text.replace("دما نُهْ درجه", "دما، نُهْ درجه")
    text = text.replace("فارنهایت است. ", "فارنهایت است، ")
    text = text.replace("هشدار ", "هشدارِ ")
    # The emphatic standalone reading keeps the same register as the lead.
    if warning_parts(text) and text.endswith("عبور نکنید."):
        text = text[:-1] + "!"
    return text


def clock(text: str) -> str:
    """Longer cues keep Pokka from continuing after very short hours."""
    text = reading(text)
    if text.startswith("ساعتِ ") and text.endswith(" است."):
        # دو است otherwise runs together as دوست.
        if text == "ساعتِ دو است.":
            text = "ساعتِ دو شده."
        return "به وقت محلی، " + text
    return text


def sustained_pitch(sound: np.ndarray, rate: int, s: Any) -> float:
    """Highest rolling median F0 in Hz, on speech before adding any station music.

    Estimate periodicity on a mono 8 kHz analysis copy. A 50 ms frame contains
    three periods at 60 Hz. Normalizing by whole-frame energy favors the first
    pitch peak over multiples. A short accent should not reject an entire take.
    """
    mono = sound.mean(axis=1) if sound.ndim > 1 else sound
    stride = max(1, round(rate / 8000))
    sr = rate / stride
    # These are analysis dimensions, independent of the station's rejection level.
    low, high = round(sr / 360), round(sr / 60)
    width, hop = 3 * high, round(sr / 100)
    if low < 1 or hop < 1 or len(mono) < width * stride:
        return 0.0
    x = mono[:len(mono) // stride * stride].reshape(-1, stride).mean(axis=1)
    frames = np.lib.stride_tricks.sliding_window_view(x, width)[::hop]
    length = round(s["radio_ravi_pitch_ms"] * sr / 1000 / hop)
    if len(frames) < length:
        return 0.0
    frames = frames - frames.mean(axis=1, keepdims=True)
    spectrum = np.fft.rfft(frames, n=2 * width)
    corr = np.fft.irfft(abs(spectrum) ** 2)
    mid = corr[:, low:high]
    peaks = (mid >= corr[:, low-1:high-1]) & (mid > corr[:, low+1:high+1])
    delay = low + np.argmax(np.where(peaks, mid, 0), axis=1)
    strength = corr[np.arange(len(corr)), delay]
    voiced = peaks.any(axis=1) & (strength > corr[:, 0] * s["radio_ravi_periodicity"] / 100)
    pitches = np.where(voiced, sr / delay, np.nan)
    windows = np.lib.stride_tricks.sliding_window_view(pitches, length)
    required = length * s["radio_ravi_voiced"] / 100
    windows = windows[np.isfinite(windows).sum(axis=1) >= required]
    return round(float(np.nanmedian(windows, axis=1).max()), 1) if windows.size else 0.0
