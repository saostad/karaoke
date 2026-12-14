"""Which language a song is sung in, and what Karaoke uses for each language.

A speech model knows about 100 languages, but how well it writes down singing differs a lot
between them, so each language has its own model for the words and for their timing. Adding one:
test models on songs with known lyrics, add a row to LANGUAGES and its settings (config.py).

`detect` listens to the isolated voice. A title says little: Persian songs often have English
titles. English, Spanish and Portuguese share an alphabet, and so do Persian and Arabic, so in
text they are told apart by their most common words, then by the letters only one of them
writes (Persian گ and ی, Arabic ة and ي).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .lyrics import Lyrics

if TYPE_CHECKING:  # the settings need LANGUAGES, and the menu bar icon should stay small
    import numpy as np

log = logging.getLogger(__name__)
SR = 16000


@dataclass(frozen=True)
class Language:
    code: str  # as in Whisper (ISO 639-1)
    name: str
    letters: re.Pattern  # what its words are written with
    phrase_lines: bool  # its model writes punctuation that shows where the lines end
    # Keys of its settings:
    asr_model: str
    align_model: str
    prompt: str
    suppress_words: str
    loop_ratio: str
    max_words_per_second: str
    # Its most common words in songs. Those that no other language with its letters has tell
    # which one a text is in ("que" is Spanish and Portuguese, "você" only Portuguese).
    words: frozenset[str] = frozenset()
    # Letters that the others with its letters don't write, for when the words say nothing.
    own_letters: re.Pattern | None = None
    # The guess for a text in its letters that nothing else tells apart: Persian, which this
    # was before Arabic came (a song list's language filter stays as it was).
    fallback: bool = False


ARABIC = re.compile(r"[؀-ۿ]")
LATIN = re.compile(r"[A-Za-zÀ-ɏ]")
LANGUAGES = {x.code: x for x in (
    Language("fa", "Persian", ARABIC, False, "asr_model_hf", "align_model",
             "asr_initial_prompt", "asr_suppress_words", "asr_loop_compression_ratio",
             "asr_max_words_per_second", frozenset(
                 "تو که از به را رو این اون با در نه دل یه یک هم چی چه بی همه ای عشق دیگه دارم "
                 "میخوام می‌خوام نمیدونم نمی‌دونم برای مثل باشه بود شد کن کرد بازم هنوز خیلی "
                 "چشمات چشمای قلبم دلم میشه می‌شه نیست هست کجا چرا وقتی منو تورو بمون برو بیا "
                 "شب گریه دنیا".split()),
             re.compile(r"[پچژگکی]"), fallback=True),
    Language("en", "English", LATIN, True, "asr_model_en", "align_model_en",
             "asr_initial_prompt_en", "asr_suppress_words_en", "asr_loop_compression_ratio_en",
             "asr_max_words_per_second_en", frozenset(
                 "the you i i'm me my your and to it is that in of what love don't be with on all "
                 "know so but this just like oh baby we when for can never want feel way go time "
                 "it's are was can't i'll got take".split())),
    # The same models and settings as English, which measured as well on Spanish songs.
    Language("es", "Spanish", LATIN, True, "asr_model_en", "align_model_en",
             "asr_initial_prompt_es", "asr_suppress_words_en", "asr_loop_compression_ratio_en",
             "asr_max_words_per_second_en", frozenset(
                 "el la que de y en un una los las yo tú tu te mi me es no por con para pero como "
                 "más mas quiero amor corazón todo esta está cuando porque nada vida sin si ya soy "
                 "eres estoy hay muy bien así noche del al lo le contigo ti eso puedo".split())),
    # The same models and settings as English, which measured as well on Portuguese songs.
    Language("pt", "Portuguese", LATIN, True, "asr_model_en", "align_model_en",
             "asr_initial_prompt_pt", "asr_suppress_words_en", "asr_loop_compression_ratio_en",
             "asr_max_words_per_second_en", frozenset(
                 "o a que de e em um uma os as eu você voce tu te meu minha não nao é por com para "
                 "mas como mais quero amor coração tudo está quando porque nada vida sem se já sou "
                 "estou tem muito bem assim noite do da no na ao contigo ti isso posso vou "
                 "também".split())),
    # The same models and settings as English: Cohere Transcribe 2 writes Arabic, and the word
    # timing model learned Arabic letters too.
    Language("ar", "Arabic", ARABIC, True, "asr_model_en", "align_model_en",
             "asr_initial_prompt_ar", "asr_suppress_words_en", "asr_loop_compression_ratio_en",
             "asr_max_words_per_second_en", frozenset(
                 "في على أنا انا انت إنت أنت انتي إنتي يا لا ما هو هي احنا نحن قلبي حبيبي حبيبتي "
                 "الله هذا هذي كل مع عن إلى الى كان اللي ليش ليه شو إيش عيني عيوني روحي الحب حبك "
                 "لو لما كيف وين بس عم راح ليلة الليل والله يلا معك عليك عندي قلبك".split()),
             re.compile(r"[ةيكىأإؤ]")),
)}


def names() -> str:
    """The languages Karaoke can write down, for a sentence: "Persian, English and Spanish"."""
    *rest, last = (x.name for x in LANGUAGES.values())
    return f"{', '.join(rest)} and {last}" if rest else last


# What "auto" means for English: the best one needs 9 GB of memory without a graphics card.
BEST, SMALL = "CohereLabs/cohere-transcribe-2.0", "CohereLabs/cohere-transcribe-2.0-nano"


def model(setting: str, device: str) -> str:
    """The model that a model setting stands for on this device ("cpu" or a graphics card)."""
    return setting if setting != "auto" else SMALL if device == "cpu" else BEST


TIMING = "mrfakename/w2v-bert-2.0-music-lyrics-ctc"  # learned from songs, so it knows long notes


def timing_model(setting: str) -> str:
    """The model that a word timing setting stands for."""
    return TIMING if setting == "auto" else setting


def of_text(text: str, likely: str | None = None) -> str | None:
    """The language a text is written in, by its letters and then by its common words: `likely`
    if it can be that one, None if it can be several or none."""
    count = {code: len(lang.letters.findall(text)) for code, lang in LANGUAGES.items()}
    most = max(count.values())
    fits = [code for code, n in count.items() if n and n == most]
    if len(fits) > 1:
        words = set(re.findall(r"[\w']+", text.lower().replace("’", "'")))  # la la la: one
        own = {c: LANGUAGES[c].words.difference(*(LANGUAGES[o].words for o in fits if o != c))
               for c in fits}
        hits = {c: len(words & own[c]) for c in fits}
        best = max(hits.values())
        fits = [c for c in fits if hits[c] == best] if best else fits
    if len(fits) > 1:  # the same words, or none: letters only one of them writes
        marks = {c: len(m.findall(text)) if (m := LANGUAGES[c].own_letters) else 0 for c in fits}
        best = max(marks.values())
        fits = [c for c in fits if marks[c] == best] if best else fits
    if likely in fits:
        return likely
    if len(fits) > 1:
        fits = [c for c in fits if LANGUAGES[c].fallback] or fits
    return fits[0] if len(fits) == 1 else None


def of_lyrics(lyrics: Lyrics, likely: str | None) -> str:
    """The language to time the words of these lyrics in."""
    return of_text(lyrics.plain_text(), likely) or likely or next(iter(LANGUAGES))


@dataclass
class Detected:
    code: str  # one that Karaoke can do
    confidence: float  # how sure the model is of it, 0..1
    heard: str  # the likeliest of all languages, maybe one Karaoke can't do
    heard_name: str
    heard_confidence: float
    certain: bool  # it is the likeliest of all, and twice as likely as the next one it can do
    model: str
    all: dict[str, float] = field(default_factory=dict)  # the likeliest few


def detect(audio16k: np.ndarray, model_id: str, device: str, vad_threshold: float,
           vad_min_gap: float, chunk_seconds: float) -> Detected | None:
    """Ask a Whisper model which language each sung passage is in, and take the average: single
    passages (a held note, "la la la") are often wrong. None: there is no singing."""
    import numpy as np

    from .vocals import split_long, vocal_regions

    regions = vocal_regions(audio16k, SR, vad_threshold, vad_min_gap)
    chunks = split_long(audio16k, SR, regions, chunk_seconds)
    if not chunks:
        return None
    codes, names, chances = _ask(audio16k, chunks, model_id, device)
    seconds = np.array([b - a for a, b in chunks])
    mean = (chances * seconds[:, None]).sum(axis=0) / seconds.sum()
    by_code = {c: float(p) for c, p in zip(codes, mean, strict=True)}
    ranked = sorted(by_code, key=lambda c: -by_code[c])
    best, second = sorted(LANGUAGES, key=lambda c: -by_code.get(c, 0.0))[:2]
    certain = ranked[0] == best and by_code[best] >= 2 * by_code.get(second, 0.0)
    found = Detected(best, round(by_code.get(best, 0.0), 2), ranked[0], names[ranked[0]],
                     round(by_code[ranked[0]], 2), certain, model_id,
                     {c: round(by_code[c], 2) for c in ranked[:3]})
    log.info("language detected", extra={"language": found.code, "likeliest": found.all,
                                         "passages": len(chunks)})
    return found


def _ask(audio: np.ndarray, chunks: list[tuple[float, float]], model_id: str, device: str
         ) -> tuple[list[str], dict[str, str], np.ndarray]:
    """Language codes, their names, and the chance of each per passage. The model is not kept:
    it is needed once per song, and loads in a second or two."""
    import numpy as np
    import torch
    from transformers import WhisperForConditionalGeneration, WhisperProcessor
    from transformers.models.whisper.tokenization_whisper import LANGUAGES as NAMES

    dtype = torch.float16 if device in ("mps", "cuda") else torch.float32
    processor = WhisperProcessor.from_pretrained(model_id)
    model = WhisperForConditionalGeneration.from_pretrained(model_id, dtype=dtype)
    model = model.to(device).eval()
    config = model.generation_config
    table = {k.strip("<|>"): v for k, v in (getattr(config, "lang_to_id", None) or {}).items()}
    if not table:
        raise ValueError(f"{model_id} can't tell languages apart")
    tokens = torch.tensor(list(table.values()))
    start = torch.tensor([[config.decoder_start_token_id]], device=device)
    rows = []
    with torch.inference_mode():
        for a, b in chunks:
            heard = processor(audio[int(a * SR):int(b * SR)], sampling_rate=SR,
                              return_tensors="pt").input_features.to(device, dtype)
            logits = model(heard, decoder_input_ids=start).logits[0, -1].float().cpu()
            rows.append(torch.softmax(logits[tokens], dim=-1).numpy())
    return list(table), {c: NAMES.get(c, c).title() for c in table}, np.array(rows)
