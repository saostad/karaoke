"""Settings: every tunable lives here, is editable on the Settings page, and is validated.

Values are stored in <data_dir>/settings.json. The data directory itself comes from the
KARAOKE_DATA_DIR env var (default ~/Karaoke) because the settings file lives inside it.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .language import LANGUAGES

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    default: Any
    kind: str  # "str" | "int" | "float" | "bool" | "choice" | "choices" (several) | "text"
    # | "url" (a website's address, or empty) | "car_layout" (ordered sections and tiles)
    # | "background" (one of Service.backgrounds) | "percents" (several, from low to high)
    help: str = ""
    choices: tuple[str, ...] = ()
    min: float | None = None
    max: float | None = None
    group: str = "General"


# The animations of visuals.STYLES (tests/test_web.py checks they are the same).
WEB_BACKGROUNDS = ("aurora", "glow", "pulse", "stars")
# Animations of earlier versions, and the one that shows instead (visuals.RESTYLED).
RESTYLED = {"waves": "aurora", "bars": "glow", "ring": "pulse"}
# The player's voice effects for recordings: VOICE_EFFECTS in static/app.js (tests check).
VOICE_EFFECTS = ("studio", "warm", "bright", "stage", "hall", "echo", "vintage", "soft", "none")
TUNE_MODES = ("off", "natural", "strong", "follow")  # auto-tune: static/app.js TUNE_MODES
NOISE_MODES = ("off", "light", "strong")  # background noise taken out: static/app.js NOISE_MODES
# How each is read: websites.SITES.
LYRICS_SITES = ("iranian.fi", "matnmusic.com", "biamusic.ir", "rozmusic.com", "ganja2music.com",
                "genius.com", "lyricstranslate.com", "navahang.com")

FIELDS: tuple[Field, ...] = (
    # Library
    Field("inbox_dir", "Inbox folder", str(Path.home() / "Karaoke" / "inbox"), "str",
          "Folder scanned by 'Scan inbox'. Drop your YouTube audio/video files here. "
          "A .txt or .lrc file with the same name is used as the lyrics.", group="Library"),
    Field("auto_process", "Process new songs automatically", True, "bool",
          "Start the pipeline as soon as a song is added.", group="Library"),
    Field("car_resume_radio", "Resume radio when the car starts", False, "bool",
          "When Android Auto requests playback, continue the last radio song even if you "
          "played other music later. Enable Start music automatically in Android Auto.",
          group="Android Auto"),
    # Stable slots, never personal playlist names, song IDs or listening history.
    Field("car_home_layout", "Home layout",
          "quick: action:radio action:dj action:surprise action:shuffle:all "
          "picks: pick1 pick2 pick3 pick4 browse: action:singers again new spotlight "
          "videos audio playlists short quick long mix languages library", "car_layout",
          "Drag a heading to move its section, or a card to move it between sections.",
          group="Android Auto"),
    Field("open_player_when_ready", "Open the player when a song you added is ready", True,
          "bool", "After you add a link or file, the Songs page switches to the player as soon "
          "as that song finishes processing.", group="Library"),
    # YouTube links
    Field("youtube_media", "Download from links as", "video", "choice",
          "video shows the music video behind the lyrics; audio downloads faster and uses "
          "less space.", choices=("video", "audio"), group="YouTube links"),
    Field("youtube_max_height", "Max video height (pixels)", 720, "int",
          "Higher looks sharper on a TV but downloads slower.", min=144, max=2160,
          group="YouTube links"),
    Field("tv_video_copy", "Convert videos that TVs can't play smoothly", True, "bool",
          "Videos in newer formats (AV1, VP9, HEVC) stutter on older TVs. Karaoke keeps the "
          "original and plays an H.264 copy.", group="Library"),
    Field("tv_video_max_height", "Converted videos: max height (pixels)", 1080, "int",
          "Larger videos are made smaller in the copy.", min=144, max=2160, group="Library"),
    Field("tv_video_crf", "Converted videos: compression", 21, "int",
          "Lower looks better and makes larger files; 18 to 24 is sensible.", min=10, max=40,
          group="Library"),
    Field("singer_pictures", "Find singers' pictures", True, "bool",
          "Looks up a picture of each singer on Wikipedia, then Deezer, for the songs that have "
          "none of their own and for the singer filter. A song's ✎ page can remove a wrong one "
          "or use your own.", group="Library"),
    Field("singer_pictures_check_seconds", "Singers' pictures: look for new singers every "
          "(seconds)", 300.0, "float",
          "Wikipedia and Deezer are asked a question every 2 seconds.",
          min=30.0, max=86400.0, group="Library"),
    Field("singer_pictures_retry_days", "Singers' pictures: look again for one not found after "
          "(days)", 30, "int", "In case a picture of them was added to those websites since.",
          min=1, max=3650, group="Library"),
    Field("youtube_max_minutes", "Longest video to accept (minutes)", 15.0, "float",
          "Stops a long mix or live stream from being downloaded by accident.",
          min=1.0, max=240.0, group="YouTube links"),
    Field("youtube_playlist_limit", "Max songs from one playlist link", 25, "int",
          "A playlist link adds up to this many of its videos.", min=1, max=500,
          group="YouTube links"),
    Field("youtube_use_subtitles", "Use the video's own lyrics subtitles", True, "bool",
          "If the uploader added subtitles in the transcription language, use them as the "
          "lyrics instead of transcribing (only uploaded subtitles, never YouTube's "
          "automatic ones).", group="YouTube links"),
    Field("youtube_cookies_browser", "Sign in with cookies from browser", "none", "choice",
          "For age-restricted videos or \"confirm you're not a bot\" errors: read your "
          "YouTube login from this browser on this computer. Cookies never leave the "
          "computer except to YouTube.",
          choices=("none", "chrome", "safari", "firefox", "edge", "brave", "chromium"),
          group="YouTube links"),
    # TV
    Field("tv_discovery", "Let the TV app find this server", True, "bool",
          "The Karaoke app on Android TV / Google TV finds this server on your network by "
          "itself (it is announced over mDNS and answers the TV's broadcast on UDP port "
          "48765), so nobody types an address. Takes effect the next time the server starts.",
          group="TV"),
    Field("thumbnail_width", "Song artwork width (pixels)", 640, "int",
          "Width of the picture taken from each song's video (or cover art) for the TV "
          "and song cards. Existing pictures are kept; delete thumb.jpg in a song's folder "
          "to remake it.", min=160, max=1920, group="TV"),
    Field("singer_steps", "Singer − and + stop at (%)",
          "0, 1, 5, 10, 15, 20, 25, 30, 40, 50, 60, 70, 80, 90, 100", "percents",
          "How loud the original voice can be made with the − and + buttons, on the TV, in the "
          "player and on the Remote page. A small change is easier to hear when it is low, so "
          "the steps are smaller there.", group="Display"),
    Field("tv_controls_hide_seconds", "Hide TV controls after (seconds)", 6.0, "float",
          "The control bar on the TV (singer volume, sync, restart) hides after this long "
          "without a button press.", min=2.0, max=60.0, group="TV"),
    # AI components
    Field("ai_auto_install", "Download the AI components automatically", True, "bool",
          "The app is small; the AI libraries download the first time a song needs "
          "processing, with progress on the Songs page (about 400 MB on a Mac, over 2 GB for "
          "the NVIDIA GPU build). Turn off to download them only when you press Download "
          "here.",
          group="AI components"),
    Field("ai_hardware", "AI components for", "auto", "choice",
          "Which build of the AI libraries to download. auto = Apple GPU on a Mac with "
          "Apple Silicon, NVIDIA GPU (CUDA) on a Windows PC that has one with a current "
          "driver, otherwise CPU. cpu = always the small CPU build. cuda = the NVIDIA build "
          "(about 2 GB more).", choices=("auto", "cpu", "cuda"), group="AI components"),
    # Device
    Field("device", "Compute device", "auto", "choice",
          "Device for faster-whisper and the word-timing aligner. auto picks Apple GPU (mps) "
          "on a Mac, CUDA if present, else CPU. Vocal separation and mlx-whisper pick "
          "their best device themselves.",
          choices=("auto", "mps", "cuda", "cpu"), group="Device"),
    Field("free_models_after_step", "Free AI models from memory after each step", True, "bool",
          "Unloads the separation, transcription and word-timing models as soon as their "
          "step finishes, so the app uses little memory while idle. Turn off to keep them "
          "loaded: each song then starts a few seconds faster but the app holds several GB.",
          group="Device"),
    Field("shutdown_timeout", "Shutdown wait (seconds)", 3.0, "float",
          "When the server is stopped, how long to wait for open pages to disconnect before "
          "closing them. Takes effect the next time the server starts.",
          min=0.5, max=120.0, group="Device"),
    Field("worker_process", "Run AI steps in a separate process", True, "bool",
          "The AI libraries load in a worker process that exits when no songs are left, so "
          "the app drops to about 50 MB while idle and a crash in an AI step cannot take "
          "the app down. Adds about 4 seconds per batch of songs. Turn off to run the "
          "steps inside the server process (only possible when the app's own environment "
          "has the AI libraries, e.g. after `uv sync --extra ai`).", group="Device"),
    Field("worker_exit_timeout", "Worker exit timeout (seconds)", 30.0, "float",
          "How long to wait for the worker process to finish and exit after the last song "
          "before stopping it forcibly.", min=1.0, max=600.0, group="Device"),
    # Vocal separation
    Field("separator_engine", "Vocal separation engine", "auto", "choice",
          "roformer-mlx = the cleanest, on the Apple GPU (a 5-minute song in about 2 minutes "
          "on an M1 Pro). demucs-mlx = Demucs on the Apple GPU: about 15 seconds, but more of "
          "the singer stays in the music. audio-separator = python-audio-separator with any of "
          "its models (many minutes per song on a Mac). auto = roformer-mlx on Apple Silicon, "
          "audio-separator elsewhere.",
          choices=("auto", "roformer-mlx", "demucs-mlx", "audio-separator"),
          group="Vocal separation"),
    Field("separator_roformer_model", "Model (roformer-mlx)",
          "model_bs_roformer_ep_368_sdr_12.9628.ckpt", "choice",
          "vocals_mel_band_roformer takes half the time, but it takes flute and violin solos "
          "for a voice and cuts them out of the music (measured 2026-12-09 on Persian songs).",
          choices=("model_bs_roformer_ep_368_sdr_12.9628.ckpt",
                   "vocals_mel_band_roformer.ckpt"), group="Vocal separation"),
    Field("separator_mlx_model", "Demucs model (demucs-mlx)", "htdemucs_ft", "choice",
          "htdemucs_ft = best Demucs vocals (only the vocal stem is computed). "
          "htdemucs = single model, slightly less clean; about the same speed here.",
          choices=("htdemucs_ft", "htdemucs"), group="Vocal separation"),
    Field("separator_mlx_shifts", "Demucs random shifts (demucs-mlx)", 1, "int",
          "Runs the model this many times on shifted audio and averages. 2 is a little "
          "cleaner and twice as slow.", min=1, max=10, group="Vocal separation"),
    Field("separator_model", "Model (audio-separator)", "auto",
          "str", "auto = BS-RoFormer (the cleanest vocals) on an NVIDIA GPU, htdemucs on a "
          "computer without one (about 3 to 4 minutes per song on a recent CPU; BS-RoFormer "
          "would take about 9). Or any model filename supported by python-audio-separator "
          "(run `uv run audio-separator --list_filter=vocals` to see options).",
          group="Vocal separation"),
    Field("separator_segment_size", "Segment size (audio-separator)", 256, "int",
          "Lower uses less memory but is slower (Roformer models).", min=32, max=4096,
          group="Vocal separation"),
    Field("separator_overlap", "Overlapping windows (audio-separator)", 2, "int",
          "Roformer models process every moment of audio this many times and blend the "
          "results. 2 is fast; 8 is slightly smoother and 4× slower.", min=2, max=50,
          group="Vocal separation"),
    Field("stem_bitrate", "Stem MP3 bitrate (kbps)", 192, "int",
          "Quality of the instrumental/vocal files the player streams.", min=64, max=320,
          group="Vocal separation"),
    # Transcription
    Field("language", "Language of the songs", "auto", "choice",
          "auto = listen to the singer and find out, for each song. Choose one if all your songs "
          "are in it (fa = Persian, en = English, es = Spanish, pt = Portuguese, ar = Arabic). "
          "You can also choose it for one song, on its ✎ Lyrics page.",
          choices=("auto", *LANGUAGES), group="Transcription"),
    Field("language_model", "Model that tells the language", "openai/whisper-small", "choice",
          "It was right for all of 9 Persian, 20 English, 20 Spanish and 7 Portuguese songs, and "
          "takes about 3 seconds per song (measured 2026-12-09 and 2026-12-10). It downloads "
          "once (1 GB).",
          choices=("openai/whisper-small", "openai/whisper-base",
                   "openai/whisper-large-v3-turbo"), group="Transcription"),
    Field("language_min_confidence", "Stop at other languages from", 0.5, "float",
          "A song that is this clearly in a language Karaoke doesn't know (0.5 = 50%) is not "
          "written down. If it is less clear, the likelier one of the languages it knows is "
          "used, and a warning at the song says so.", min=0.0, max=1.0, group="Transcription"),
    Field("asr_backend", "Transcription engine", "transformers", "choice",
          "transformers = a Hugging Face model (best for Persian singing; runs on the Apple "
          "GPU). mlx = stock Whisper via MLX (Apple Silicon only). faster-whisper = stock "
          "Whisper via CTranslate2 (CPU/CUDA). auto = transformers.",
          choices=("auto", "transformers", "mlx", "faster-whisper"), group="Transcription"),
    Field("asr_persian_vowels", "Mark Persian short vowels from audio", False, "bool",
          "Uses AvaSanj with AvazNevis on new recordings. Leaves uncertain vowels unmarked. "
          "The first download is about 1.3 GB.", group="Transcription"),
    Field("asr_vowel_confidence", "Minimum confidence for Persian vowels", 0.55, "float",
          min=0, max=1, group="Transcription"),
    Field("asr_model_hf", "Persian transcription model", "givia/whisper-large-v3-turbo-persian",
          "choice",
          "AvazNevis (saostad/persian-karaoke-asr) combines Givia, Taraneh and acoustic alignment. "
          "It runs locally and needs additional downloads on first use. "
          "Other models' character errors on 9 sung Persian songs "
          "(lower is better), measured 2026-12-08: givia/whisper-large-v3-turbo-persian 12.8% "
          "(fastest); MohammadGholizadeh/whisper-large-v3-turbo-persian 14.4%; BuzzASR/persian "
          "24.6% (15.4% with the unheard-line check); openai/whisper-large-v3 (stock Whisper, "
          "not Persian-tuned) often answers «موسیقی» on singing. Each model downloads once "
          "(1.6–3 GB) the first time it is used. To compare, change this, then press Process "
          "on a song; the lyrics history keeps each model's version.",
          choices=("givia/whisper-large-v3-turbo-persian",
                   "saostad/persian-karaoke-asr",
                   "MohammadGholizadeh/whisper-large-v3-turbo-persian",
                   "BuzzASR/persian",
                   "openai/whisper-large-v3"),
          group="Transcription"),
    Field("asr_model_en", "English, Spanish, Portuguese and Arabic transcription model", "auto",
          "choice",
          "auto = Cohere Transcribe 2, or its small version (nano) on a computer without a "
          "graphics card, where the large one needs 9 GB of memory. Wrong, missing and extra "
          "words on the 20 English songs of the Jam-ALT test (lower is better; over a third are "
          "sounds like \"ooh\", or \"doing\" for \"doin'\"), measured 2026-12-09: "
          "CohereLabs/cohere-transcribe-2.0 19.9%; Qwen/Qwen3-ASR-1.7B-hf 20.8%; "
          "CohereLabs/cohere-transcribe-2.0-nano 22.3% (the smallest and fastest); "
          "openai/whisper-large-v3-turbo 23.0%. On the 20 Spanish songs of Jam-ALT, measured "
          "2026-12-10: Cohere Transcribe 2 10.3%; Qwen3-ASR 14.0%; whisper-large-v3-turbo "
          "14.1%; nano 22.6%. On 7 Portuguese songs (lyrics from LRCLIB): Cohere Transcribe 2 "
          "10.5%; nano 16.8%. Arabic songs use it too (not measured). Each downloads once (1–5 GB) "
          "the first time it is used.",
          choices=("auto", "CohereLabs/cohere-transcribe-2.0",
                   "CohereLabs/cohere-transcribe-2.0-nano",
                   "Qwen/Qwen3-ASR-1.7B-hf", "openai/whisper-large-v3-turbo"),
          group="Transcription"),
    Field("asr_model_mlx", "mlx-whisper model", "mlx-community/whisper-large-v3-mlx", "str",
          "Hugging Face repo of an MLX Whisper model.", group="Transcription"),
    Field("asr_model_faster", "faster-whisper model", "large-v3", "str",
          "Model name or Hugging Face repo for faster-whisper.", group="Transcription"),
    Field("asr_compute_type", "faster-whisper compute type", "int8", "choice",
          "int8 is fastest on CPU.", choices=("int8", "int8_float32", "float16", "float32"),
          group="Transcription"),
    Field("asr_beam_size", "Beam size", 1, "int",
          "Higher is slower; on sung Persian it did not improve results.",
          min=1, max=10, group="Transcription"),
    Field("asr_repetition_penalty", "Repetition penalty", 1.0, "float",
          "1.0 = off. Songs repeat lines, so penalties change correct chorus words.",
          min=1.0, max=2.0, group="Transcription"),
    Field("asr_no_repeat_ngram", "Block repeated word groups", 0, "int",
          "0 = off. A value of 3 forbids repeating any 3-word phrase, which breaks choruses.",
          min=0, max=10, group="Transcription"),
    Field("asr_loop_compression_ratio", "Loop detection level, Persian", 3.0, "float",
          "A passage whose text compresses more than this is stuck in a loop and is decoded "
          "again with the loop guards below. A chorus sung 3 times measures about 2.5; real "
          "loops measured 3.1 and up.", min=1.5, max=10.0, group="Transcription"),
    Field("asr_loop_compression_ratio_en", "Loop detection level, English, Spanish, Portuguese, "
          "Arabic", 8.0, "float", "The same for English, Spanish, Portuguese and Arabic songs. "
          "English choruses "
          "measured up to 3.7 and real loops 39 and up.",
          min=1.5, max=50.0, group="Transcription"),
    Field("asr_loop_repetition_penalty", "Loop retry: repetition penalty", 1.2, "float",
          "", min=1.0, max=2.0, group="Transcription"),
    Field("asr_loop_no_repeat_ngram", "Loop retry: block repeated word groups", 3, "int",
          "", min=0, max=10, group="Transcription"),
    Field("asr_loop_temperature", "Loop retry: temperature (mlx only)", 0.4, "float",
          "mlx-whisper has no repetition penalty, so it samples instead.", min=0.0, max=1.0,
          group="Transcription"),
    Field("asr_condition_on_previous", "Condition on previous text", False, "bool",
          "Off reduces repeated/made-up lines on music.", group="Transcription"),
    Field("asr_initial_prompt", "Transcription prompt, Persian",
          "متن ترانه‌ی یک آهنگ فارسی.", "text",
          "Hint text given to mlx/faster-whisper (same text is given to external agents as "
          "guidance).",
          group="Transcription"),
    Field("asr_initial_prompt_en", "Transcription prompt, English", "The lyrics of a song.",
          "text", "The same for English songs.", group="Transcription"),
    Field("asr_initial_prompt_es", "Transcription prompt, Spanish", "La letra de una canción.",
          "text", "The same for Spanish songs.", group="Transcription"),
    Field("asr_initial_prompt_pt", "Transcription prompt, Portuguese",
          "A letra de uma canção.", "text", "The same for Portuguese songs.",
          group="Transcription"),
    Field("asr_initial_prompt_ar", "Transcription prompt, Arabic", "كلمات أغنية.", "text",
          "The same for Arabic songs.", group="Transcription"),
    Field("asr_suppress_words_en", "Words to suppress on retry, English, Spanish, Portuguese, "
          "Arabic", "", "text", "The same for English, Spanish, Portuguese and Arabic songs. None "
          "are needed with "
          "the tested models.",
          group="Transcription"),
    Field("asr_suppress_words", "Words to suppress on retry, Persian", "موسیقی", "text",
          "Whisper sometimes answers a sung passage with just this word (\"music\"). Such "
          "passages are transcribed again with these words banned. Comma-separated.",
          group="Transcription"),
    Field("asr_hf_force_language", "Tell the model the language", True, "bool",
          "transformers engine: decode as the transcription language instead of letting the "
          "model guess it from each passage (a wrong guess writes Arabic or English text).",
          group="Transcription"),
    Field("asr_hf_timestamps", "Timestamp mode", True, "bool",
          "transformers engine: decode with Whisper timestamp tokens. Models trained for it "
          "(such as givia/whisper-large-v3-turbo-persian) then stay silent on music instead "
          "of inventing words.", group="Transcription"),
    Field("asr_max_words_per_second", "Most words per second, Persian", 6.0, "float",
          "A passage whose transcription has more words than this per second of audio is "
          "dropped as made-up text (speech models sometimes output memorized news or "
          "subtitle text on near-silent audio). Normal singing is 1–3 words per second.",
          min=2.0, max=30.0, group="Transcription"),
    Field("asr_max_words_per_second_en", "Most words per second, English, Spanish, Portuguese, "
          "Arabic", 9.0, "float", "The same for English, Spanish, Portuguese and Arabic songs: "
          "their words are "
          "short, the fastest raps have 6 to 7 per second, and the 20 Spanish songs of "
          "JamendoLyrics at most 6.6.", min=2.0, max=30.0, group="Transcription"),
    Field("asr_chunk_seconds", "Max passage length (s)", 28, "int",
          "Sung regions are cut at breaths into passages no longer than this.",
          min=5, max=30, group="Transcription"),
    Field("vad_threshold", "Singing detection level", 0.1, "float",
          "Parts of the vocal track quieter than this fraction of its loud level count as "
          "silence and are not transcribed (stops made-up lyrics in instrumental parts).",
          min=0.01, max=0.9, group="Transcription"),
    Field("vad_min_gap", "Shortest pause between passages (s)", 1.5, "float",
          "Pauses shorter than this stay inside one passage.", min=0.2, max=10.0,
          group="Transcription"),
    # Word check
    Field("words_check", "Fix misheard words with the song's real lyrics", True, "bool",
          "After transcribing, looks for the song's lyrics in the description of its YouTube "
          "video, on LRCLIB (lrclib.net, a free lyrics database) and on lyrics websites, and "
          "writes the words the AI misheard the way the lyrics do. What was sung and when "
          "still comes from the recording. Sent as search words: the song's title and artist, "
          "and a few of the words heard (see below). The audio stays on this computer.",
          group="Word check"),
    Field("words_check_sites", "Lyrics websites to search", ", ".join(LYRICS_SITES), "choices",
          "Searched when the video's description and LRCLIB don't have the lyrics. The app "
          "opens a few of the pages they find and keeps only the part that matches what was "
          "sung.", choices=LYRICS_SITES, group="Word check"),
    Field("words_check_pages", "Most website pages to open per song", 20, "int",
          "Most songs need 1 to 4. 0 turns the websites off.", min=0, max=100,
          group="Word check"),
    Field("words_check_pages_per_search", "Pages to open per website search", 3, "int",
          "The results of each search that look most like the title.", min=1, max=20,
          group="Word check"),
    Field("words_check_alike", "Only pages whose address looks like the title", 0.5, "float",
          "How much of the page's address must be like the singer and title (0.5 = 50%). Lower "
          "opens more pages of other songs.", min=0.0, max=1.0, group="Word check"),
    Field("words_check_heard_lines", "Pieces of the heard words to search for", 3, "int",
          "When the title finds nothing, short pieces of what the AI heard are searched for on "
          "iranian.fi, which can search inside lyrics. 0 never sends any heard words.",
          min=0, max=10, group="Word check"),
    Field("words_check_heard_words", "Words in each of these pieces", 4, "int",
          "Fewer words find more songs; more words find the right one more surely, if none of "
          "them was misheard.", min=2, max=10, group="Word check"),
    Field("words_check_pause", "Pause between requests to a website (seconds)", 1.0, "float",
          "So the app is no more trouble to a website than a person reading it.", min=0.5,
          max=30.0, group="Word check"),
    Field("words_check_min_match", "Lyrics must match at least", 0.4, "float",
          "How much of what the AI heard the lyrics found must explain before they are used "
          "(0.4 = 40%). On 9 test songs the right lyrics scored 0.83 to 0.96 and other songs' "
          "lyrics 0.04 at most.", min=0.1, max=0.95, group="Word check"),
    Field("words_check_good_match", "Stop searching at a match of", 0.75, "float",
          "Lyrics that match this well are used at once. Below it, the search goes on and the "
          "best match is used.", min=0.1, max=1.0, group="Word check"),
    Field("words_check_min_line", "Each line must match at least", 0.4, "float",
          "A line of the lyrics that matches what was heard there less than this is not used; "
          "that part stays as the AI heard it.", min=0.0, max=1.0, group="Word check"),
    Field("words_check_added_words", "Add up to this many missed words in a row", 2, "int",
          "Words the AI missed inside a line it heard are added from the lyrics. Longer gaps "
          "are left alone: the singer may have skipped them.", min=0, max=10,
          group="Word check"),
    Field("words_check_extra_letters", "Remove made-up words of up to this many letters", 3,
          "int", "A word this short that the AI heard in the middle of a line, but that the "
          "line doesn't have, is removed. Longer ones stay. 0 keeps them all.", min=0, max=10,
          group="Word check"),
    Field("words_check_searches", "Most searches per song", 12, "int",
          "On LRCLIB. It lists Persian songs in Latin letters with varying spellings, so "
          "several are tried, about 3 per second. Most songs need 1 to 5.", min=1, max=50,
          group="Word check"),
    Field("words_check_youtube_results", "YouTube results to learn spellings from", 8, "int",
          "When the song's own title finds nothing, YouTube is searched for it and the titles "
          "of other uploads are tried. 0 turns this off.", min=0, max=30, group="Word check"),
    Field("words_check_youtube_length", "Only uploads of about the same length", 0.15, "float",
          "How much longer or shorter another upload may be to count as the same song "
          "(0.15 = 15%).", min=0.0, max=1.0, group="Word check"),
    Field("words_check_timeout", "Wait for an answer (seconds)", 15.0, "float",
          "How long to wait for LRCLIB or a lyrics website before going on without it.",
          min=2.0, max=120.0, group="Word check"),
    # Alignment
    Field("align_enabled", "Refine word timing with forced alignment", True, "bool",
          "Finds when each word is sung, in the isolated vocals.",
          group="Alignment"),
    Field("align_model", "Persian word timing model",
          "jonatasgrosman/wav2vec2-large-xlsr-53-persian", "str",
          "Hugging Face wav2vec2 CTC model whose vocabulary covers Persian letters.",
          group="Alignment"),
    Field("align_model_en", "English, Spanish, Portuguese and Arabic word timing model", "auto",
          "choice",
          "auto = mrfakename/w2v-bert-2.0-music-lyrics-ctc, which learned from songs (2.2 GB, "
          "downloads once). Words that started within 0.3 seconds of where they are sung, and "
          "more than a second off, on 20 English songs, measured 2026-12-10: that model 98.6% "
          "and 0.4%; CohereLabs/cohere-transcribe-2.0 97.1% and 1.0%, and it can be two seconds "
          "late after a long note. On the 20 Spanish songs of JamendoLyrics (5269 words, "
          "measured 2026-12-10): that model 99.4% and 0.1%; jonatasgrosman/wav2vec2-large-xlsr-"
          "53-spanish 98.4% and 0.7%; Cohere 98.6% and 0.6%. Portuguese lines that started "
          "within half a second of LRCLIB's times, on 5 songs: that model 97.8%; Cohere 96.7%. "
          "Arabic songs use it too (it knows Arabic letters; not measured).",
          choices=("auto", "CohereLabs/cohere-transcribe-2.0",
                   "CohereLabs/cohere-transcribe-2.0-nano",
                   "mrfakename/w2v-bert-2.0-music-lyrics-ctc"), group="Alignment"),
    Field("align_min_score", "Minimum alignment confidence", -4.0, "float",
          "Mean log-probability a line needs to accept the aligned timing; lines below keep "
          "their Whisper/.lrc timing. Lower accepts more. Not used with Cohere's timing model, "
          "whose scores say nothing about that.", min=-20.0, max=0.0,
          group="Alignment"),
    Field("align_min_heard", "Drop transcribed lines the aligner cannot hear", 0.25, "float",
          "For machine transcriptions only: the word-timing model transcribes each passage on "
          "its own, and a line sharing less than this fraction of its letters with what it "
          "heard is removed as made-up text (speech models sometimes invent news or credits "
          "text on instrumental parts). Real lyrics measured 0.31 or more on 9 test songs; "
          "made-up text mostly 0–0.25. 0 turns the check off. Only used for Persian: the English "
          "timing models can't transcribe, and Cohere's transcription model stays silent during "
          "music.",
          min=0.0, max=0.9, group="Alignment"),
    Field("align_voice_level", "Words last while the voice is this loud", 0.2, "float",
          "A word ends when the singer's voice gets quieter than this share of its loud parts, "
          "so a long note is highlighted to its end and no countdown starts during it. It also "
          "starts words after a pause when the voice comes in. Lower follows softer notes, but "
          "echoes too. 0 = only use the times of the word timing model.",
          min=0.0, max=0.9, group="Alignment"),
    Field("align_chunk_seconds", "Alignment chunk length (s)", 30, "int",
          "Audio is fed to the alignment model in chunks of this length.", min=5, max=120,
          group="Alignment"),
    # Display
    Field("max_words_per_line", "Max words per lyric line", 10, "int",
          "Longer passages are split at the singer's pauses into lines of at most this many "
          "words.",
          min=2, max=30, group="Display"),
    Field("line_balance_weight", "Line split: prefer even halves", 0.08, "float",
          "When splitting a long line, how much an even split counts against a longer pause "
          "(seconds of pause per word of imbalance).", min=0.0, max=1.0, group="Display"),
    Field("lead_in_seconds", "Show next line this early (s)", 1.5, "float",
          "How long before a line starts it becomes the current line, once the line above "
          "has been sung to its last word (a line is never cut off early).", min=0.0, max=10.0,
          group="Display"),
    Field("line_scroll_ms", "Scroll to the next line in (ms)", 400, "int",
          "When a line is finished, it glides up and the next one grows into its place. 0 "
          "changes the lines at once. Also used in exported videos.", min=0, max=1500,
          group="Display"),
    Field("lyrics_clear_gap", "Clear sung lyrics in breaks of at least (s)", 5.0, "float",
          "When nothing is sung for at least this long after a line (or it was the last line), "
          "the line fades from the screen instead of staying until the next one. 0 keeps it.",
          min=0.0, max=120.0, group="Display"),
    Field("lyrics_clear_after", "Keep a sung line before a break for (s)", 2.0, "float",
          "How long such a line stays after its last word, so it doesn't disappear while the "
          "singer still holds the last note.", min=0.0, max=30.0, group="Display"),
    Field("player_controls_hide_seconds", "Hide player controls after (seconds)", 3.0, "float",
          "On a computer or phone, the player's buttons, the song's name and the mouse pointer "
          "hide after this long while a song plays. Move the mouse or tap the screen to show "
          "them again. 0 keeps them on screen.", min=0.0, max=60.0, group="Display"),
    Field("autoplay_next", "Autoplay: play the next song when one ends", True, "bool",
          "The next one down in the list the song was picked from (search results and filters "
          "included); after the last, the first. Each screen can turn it on or off with the "
          "player's Autoplay switch (⏭ on the TV), which it remembers.", group="Display"),
    Field("dj_variety", "DJ Mix: variety", 8, "int",
          "DJ Mix goes on with one of this many songs closest in mood to the one playing. "
          "1 always takes the closest; more is less predictable.", min=1, max=50, group="Display"),
    Field("dj_artist_gap", "DJ Mix: songs before the same singer again", 4, "int",
          "Where there are enough songs close in mood.", min=1, max=20, group="Display"),
    Field("autoplay_wait_seconds", "Autoplay: wait before the next song (seconds)", 8, "int",
          "Its name shows meanwhile, with Play now and Stop. 0 starts it at once.", min=0,
          max=60, group="Display"),
    # radio (radio.py, static/radio.js)
    Field("radio_on", "Presenter between the songs", True, "bool",
          "The presenter waits for each song to finish.", group="Radio"),
    Field("radio_name", "Station name", "Dorna Radio", "str", group="Radio"),
    Field("radio_name_fa", "Station name in Persian", "رادیو دورنا", "str", group="Radio"),
    Field("radio_opening", "Play the station intro", True, "bool", group="Radio"),
    Field("radio_yalda_pause", "Yalda greeting comma pause (s)", 0.14, "float",
          min=0, max=1, group="Radio"),
    Field("radio_birthdays", "Birthday dedications", True, "bool",
          "Introduce birthday songs with a greeting for listeners born this month.", group="Radio"),
    Field("radio_occasions", "Special day messages", True, "bool",
          "Christmas, New Year, Nowruz, Yalda and other holidays, "
          "on the listener’s local date.", group="Radio"),
    Field("radio_occasion_every", "Songs between special day messages", 4, "int",
          "0: only the first message.", min=0, max=50, group="Radio"),
    Field("radio_schedule", "Local hour and music energy", "05=90, 11=55, 14=75, 18=40, 21=10",
          "str", "Morning, noon, afternoon, evening and night in order. Each pair gives the "
          "start hour (0–23) and energy (0 for calm to 100 for lively).", group="Radio"),
    Field("radio_duplicate_match", "Recording match (%)", 98, "int",
          "Use one copy in radio when both stems follow the same pattern. "
          "Library files and playlists stay unchanged.", min=1, max=100, group="Radio"),
    Field("radio_duplicate_min_seconds", "Minimum recording length to compare (s)", 30, "int",
          "Short clips can have similar levels even when they sound different.",
          min=2, max=300, group="Radio"),
    Field("radio_duplicate_seconds", "Recording duration tolerance (s)", 2, "float",
          "Compare copies whose lengths differ by at most this much.",
          min=0, max=60, group="Radio"),
    Field("radio_rotation_percent", "Library to hear before a repeat (%)", 80, "int",
          "Plays on every screen count. Songs heard longest ago and new songs share equal "
          "chances.", min=0, max=95, group="Radio"),
    Field("radio_repeat_gap", "Recent recordings to play last", 20, "int",
          "On one device, before its plays reach the radio.",
          min=0, max=50, group="Radio"),
    Field("radio_pool_percent", "Minimum library share per period (%)", 25, "int",
          "These songs go first in their period, then the rest of the library.",
          min=1, max=100, group="Radio"),
    Field("radio_station_music", "Use station music between songs", True, "bool",
          "Turn off to use the previous song’s instrumental and optional chime.", group="Radio"),
    Field("radio_interludes", "Instrumental excerpts", "", "text",
          "One per line. Enter the song ID from its player link and the start in seconds, "
          "separated by a space.", group="Radio"),
    Field("radio_interlude_every", "Songs between excerpts", 4, "int",
          "Alternate before and after the presenter. Set to 0 to turn off.",
          min=0, max=50, group="Radio"),
    Field("radio_interlude_seconds", "Excerpt length (s)", 6.5, "float",
          min=2, max=15, group="Radio"),
    Field("radio_interlude_fade", "Excerpt fade (s)", 0.9, "float",
          min=0.1, max=3, group="Radio"),
    Field("radio_skip_intro", "Shorten long song intros on radio", False, "bool",
          "Uses the time before singing set in Display.", group="Radio"),
    Field("radio_song_seconds", "Radio song target (s)", 180, "int",
          "After the intro skip, look for a vocal pause to fade out. Set to 0 for full songs.",
          min=0, max=3600, group="Radio"),
    Field("radio_song_fade_seconds", "Song fade-out (s)", 4.0, "float",
          "The music fades before the presenter starts.", min=2, max=5, group="Radio"),
    Field("radio_fade_search_seconds", "Wait for a vocal pause (s)", 30, "int",
          "Keep the full song if no suitable pause starts in this window.",
          min=0, max=300, group="Radio"),
    Field("radio_vocal_quiet_percent", "Vocal pause threshold (%)", 55, "int",
          "Maximum vocal level compared with the loudest singing in that song.",
          min=0, max=100, group="Radio"),
    Field("radio_tail_silence_seconds", "Skip ending silence (s)", 1.5, "float",
          "Minimum continuous quiet at the end of both tracks. Set to 0 to keep it.",
          min=0, max=30, group="Radio"),
    Field("radio_tail_db", "Ending silence threshold (dB)", -52, "int",
          "Relative to loud passages in each frequency band. Lower values keep quieter sounds.",
          min=-60, max=-35, group="Radio"),
    Field("radio_tail_fade_ms", "Fade into the presenter (ms)", 250, "int",
          "Starts after the last audible sound.", min=50, max=1000, group="Radio"),
    Field("radio_news", "Georgia news in Persian", False, "bool", group="Radio"),
    Field("radio_news_review", "Check each news recording", False, "bool",
          "Uses Smart Voices and Dictate with AvazNevis on the radio Mac. "
          "Unverified stories stay off air.", group="Radio"),
    Field("radio_news_match", "Minimum news reading match (%)", 85, "int",
          min=1, max=100, group="Radio"),
    Field("radio_news_name_match", "Minimum place name match (%)", 78, "int",
          min=1, max=100, group="Radio"),
    Field("radio_news_attempts", "Readings to try per news item", 3, "int",
          min=1, max=3, group="Radio"),
    Field("radio_news_gap_ms", "Longest pause within a news item (ms)", 1000, "int",
          min=100, max=5000, group="Radio"),
    Field("radio_ravi_pitch_hz", "Ravi pitch ceiling (Hz)", 180, "int",
          "Review another take if the voice stays above this pitch.",
          min=110, max=320, group="Radio"),
    Field("radio_ravi_pitch_ms", "Ravi pitch window (ms)", 800, "int",
          min=300, max=3000, group="Radio"),
    Field("radio_ravi_periodicity", "Ravi pitch confidence (%)", 55, "int",
          "Minimum autocorrelation for a voiced frame.", min=20, max=85, group="Radio"),
    Field("radio_ravi_voiced", "Voiced share of pitch window (%)", 32, "int",
          min=10, max=90, group="Radio"),
    Field("radio_news_times", "News times in Atlanta", "hourly", "str",
          "Hourly or four times in order, e.g. 07:30, 12:30, 17:30, 20:30.", group="Radio"),
    Field("radio_news_repeats", "Reuse stories still confirmed by their sources", True, "bool",
          group="Radio"),
    Field("radio_news_lead", "Prepare news ahead (min)", 25, "int", min=5, max=90, group="Radio"),
    Field("radio_news_early", "Prepare midday and culture ahead (min)", 60, "int",
          min=5, max=120, group="Radio"),
    Field("radio_news_pause", "Pause between headlines (s)", 0.12, "float", min=0, max=3,
          group="Radio"),
    Field("radio_news_advice_pause", "Ravi pause before safety advice (s)", 0.36, "float",
          min=0.1, max=0.7, group="Radio"),
    Field("radio_news_section_pause", "Pause between news sections (s)", 0.8, "float",
          min=0, max=3, group="Radio"),
    Field("radio_news_brief", "Short forecast", "alerts", "choice",
          choices=("alerts", "always", "never"), group="Radio"),
    Field("radio_news_window", "News available for (min)", 30, "int", min=1, max=60, group="Radio"),
    Field("radio_news_minimum", "Shortest bulletin (s)", 10, "int", min=10, max=60, group="Radio"),
    Field("radio_news_target", "News length (s)", 42, "int", min=30, max=60, group="Radio"),
    Field("radio_news_ceiling", "Longest bulletin (s)", 60, "int", min=30, max=90, group="Radio"),
    Field("radio_news_sports", "Sports in each bulletin", True, "bool",
          "One verified result or upcoming game, with Georgia teams first.", group="Radio"),
    Field("radio_news_national", "US and international games", True, "bool",
          "Include other NBA and NFL games, the Premier League and Champions League.",
          group="Radio"),
    Field("radio_news_uga_timeout", "Georgia calendar timeout (s)", 30, "int",
          min=1, max=120, group="Radio"),
    Field("radio_news_sports_workers", "Parallel sports sources", 4, "int",
          min=1, max=10, group="Radio"),
    Field("radio_news_highlights", "Concerts, comedy and holidays", True, "bool",
          group="Radio"),
    Field("radio_news_tomorrow", "Include tomorrow’s events", True, "bool",
          "When off, include only today’s events in Atlanta time.", group="Radio"),
    Field("radio_news_ahead", "Announce major events ahead (days)", 14, "int",
          "Concerts, comedy, soccer and holiday celebrations. Park programmes stay limited "
          "to today and tomorrow.", min=0, max=60, group="Radio"),
    Field("radio_news_airings", "Repeats of a story per day", 3, "int",
          "Weather and alerts are always included.", min=1, max=24, group="Radio"),
    Field("radio_news_same_degrees", "Call the temperature unchanged within (°F)", 2, "int",
          "Compares today with yesterday until noon, then tomorrow with today.",
          min=0, max=10, group="Radio"),
    Field("radio_news_feels_degrees", "Say how it feels when it differs by (°F)", 3, "int",
          min=1, max=30, group="Radio"),
    Field("radio_news_alerts", "Georgia weather alerts", True, "bool",
          "National Weather Service. Severe warnings also air between bulletins.",
          group="Radio"),
    Field("radio_news_alert_items", "Weather alerts per bulletin", 3, "int",
          "Others take turns. Severe warnings always air.", min=1, max=6, group="Radio"),
    Field("radio_news_alert_seconds", "Check weather alerts every (s)", 60, "int",
          min=30, max=900, group="Radio"),
    Field("radio_news_alert_gap", "Time between severe warnings (min)", 5, "int",
          "Tornado warnings don’t wait.", min=1, max=60, group="Radio"),
    Field("radio_news_events", "Events per bulletin", 2, "int",
          "Maximum across all calendars in the events section.",
          min=0, max=2, group="Radio"),
    Field("radio_news_days", "Oldest local news (days)", 6, "int", min=1, max=6, group="Radio"),
    Field("radio_news_history", "News history (days)", 14, "int", min=1, max=90, group="Radio"),
    Field("radio_news_community", "Iranian community share (%)", 20, "int", min=0, max=40,
          group="Radio"),
    Field("radio_news_fresh", "Oldest forecast (hours)", 18, "int", min=1, max=24, group="Radio"),
    Field("radio_news_timeout", "News source timeout (s)", 12, "int", min=1, max=60, group="Radio"),
    Field("radio_news_mb", "News source size limit (MB)", 8, "int", min=1, max=32, group="Radio"),
    Field("radio_news_retry", "Retry missing news (min)", 5, "int", min=1, max=30, group="Radio"),
    Field("radio_listeners", "Listener voice notes", False, "bool", group="Radio"),
    Field("radio_listener_every", "Songs between listener notes", 6, "int", min=1, max=100,
          group="Radio"),
    Field("radio_listener_seconds", "Longest voice note (s)", 45, "int", min=5, max=120,
          group="Radio"),
    Field("radio_listener_pair_minutes", "Phone pairing code lifetime (min)", 5, "int",
          min=1, max=15, group="Radio"),
    Field("radio_listener_review_days", "Phone inbox access (days)", 90, "int",
          min=1, max=365, group="Radio"),
    Field("radio_listener_limit", "Voice inbox capacity", 50, "int", min=1, max=500, group="Radio"),
    Field("radio_listener_days", "Approved notes on air (days)", 7, "int", min=1, max=30,
          group="Radio"),
    Field("radio_listener_poll", "Check inbox every (s)", 60, "int", min=10, max=3600,
          group="Radio"),
    Field("radio_listener_intro", "Introduce a listener", "این پیام رو یکی از شنونده‌های "
          "رادیو دورنا برامون فرستاده. با هم بشنویم.", "str", group="Radio"),
    Field("radio_messages", "Your messages", "", "text",
          "One a line, in Persian or English: birthdays, news, jokes. They take turns.",
          group="Radio"),
    Field("radio_message_every", "A message every (songs)", 3, "int", "0: never.", min=0, max=50,
          group="Radio"),
    Field("radio_ident_every", "The station's name every (songs)", 2, "int", "0: never.", min=0,
          max=50, group="Radio"),
    Field("radio_time_every", "The time every (songs)", 3, "int", "0: never.", min=0, max=50,
          group="Radio"),
    Field("radio_weather_every", "The weather every (songs)", 6, "int",
          "Where the listener is, about; from Open-Meteo.com through the web player's website. "
          "0: never.", min=0, max=50, group="Radio"),
    Field("radio_language", "The presenter speaks", "follow the song", "choice",
          choices=("follow the song", "Persian", "English"), group="Radio"),
    Field("radio_singer_volume", "Original singer on the radio (%)", 100, "int",
          "The Singer slider of the player changes it on that device.", min=0, max=100,
          group="Radio"),
    Field("radio_preload_seconds", "Prepare the break and next song ahead (s)", 90, "int",
          "Downloads both tracks and prepares the voice and music for the break.", min=0,
          max=300, group="Radio"),
    Field("radio_presenter_db", "Presenter gain (dB)", 2.5, "float",
          "Between songs only. Set to 0 for the original level.", min=-6, max=6, group="Radio"),
    Field("radio_presenter_peak", "Presenter peak limit (%)", 78, "int",
          "Leaves room for background music when boosting speech.", min=50, max=100,
          group="Radio"),
    Field("radio_noise_db", "Presenter noise reduction (dB)", 8.0, "float",
          "Reduce steady sound in quiet passages. Set to 0 to bypass.", min=0, max=15,
          group="Radio"),
    Field("radio_noise_floor", "Presenter noise ceiling (dBFS)", -34, "int",
          "Lower this if quiet speech sounds too soft.", min=-65, max=-30, group="Radio"),
    Field("radio_dorna_echo", "Dorna ping-pong echo (%)", 0, "int",
          "At zero, Pocket reads Radio Dorna in one phrase. Raise for the recorded name and echo.",
          min=0, max=100, group="Radio"),
    Field("radio_dorna_match", "Dorna voice match (%)", 75, "int",
          "Minimum similarity to the recorded name before applying its echo.",
          min=50, max=100, group="Radio"),
    Field("radio_presence_db", "Presenter clarity (dB)", 2.5, "float",
          "Bring consonants forward and soften low mids. Set to 0 for a flat response.",
          min=0, max=5, group="Radio"),
    Field("radio_voice_kbps", "Presenter quality (kbps)", "128", "choice",
          choices=("64", "96", "128", "160"), group="Radio"),
    Field("radio_peak_trim_db", "Maximum MP3 peak correction (dB)", 3.0, "float",
          "Stop and report an encoding problem if a clip needs a larger volume cut.",
          min=1, max=6, group="Radio"),
    Field("radio_music_level", "Music under the presenter (%)", 22, "int", min=0, max=100,
          group="Radio"),
    Field("radio_dialogue_every", "Persian duet every (songs)", 0, "int",
          "0 turns off presenter conversations.", min=0, max=50, group="Radio"),
    Field("radio_recorded_duets", "Recorded Persian duets", "", "text",
          "One approved MP3 filename per line from radio/duets. Replaces generated conversations.",
          group="Radio"),
    Field("radio_cohost_fa", "Persian co-host", "tiny-ava-v2-parisa", "str",
          "Smart Voices voice ID for the second presenter.", group="Radio"),
    Field("radio_dialogue_pause", "Pause between presenters (s)", 0.12, "float",
          min=0, max=2, group="Radio"),
    Field("radio_recitals", "Persian lyric recitals", "", "text",
          "One per line: song ID = short passage from its lyrics. Checked with Dictate "
          "on the radio Mac and rotated with stories after that song.", group="Radio"),
    Field("radio_story_chance", "Stories or recitals (%)", 50, "int",
          "Chance of a story or recital instead of the usual recap, when available.",
          min=0, max=100, group="Radio"),
    Field("radio_music_gap", "Music between sentences (s)", 1.6, "float", min=0, max=10,
          group="Radio"),
    Field("radio_music_peak", "Music between sentences (%)", 65, "int", min=0, max=100,
          group="Radio"),
    Field("radio_duck_seconds", "Fade into the announcement (s)", 0.7, "float", min=0.1,
          max=5, group="Radio"),
    Field("radio_fade_seconds", "Music after the announcement (s)", 2.4, "float", min=0.1,
          max=10, group="Radio"),
    Field("radio_music_threshold", "Minimum instrumental level (%)", 70, "int",
          "Minimum share of the usual music level for song fades and presenter backing.",
          min=0, max=100, group="Radio"),
    Field("radio_chime", "Chime after the presenter", True, "bool", group="Radio"),
    Field("radio_names", "Singers' names in Persian", "", "text",
          "For singers the presenter leaves out. One a line: Ebi = ابی", group="Radio"),
    Field("radio_title_letters", "Longest song title to say (letters)", 45, "int", min=0, max=200,
          group="Radio"),
    Field("radio_voice_url", "Smart Voices address", "http://127.0.0.1:7341", "url",
          "The app on this computer that speaks for the presenter.", group="Radio"),
    Field("radio_voice_fa", "Persian voice", "pocket-v2", "str",
          "As Smart Voices names it: pocket-v2, tiny-ava, amir, gyro…", group="Radio"),
    Field("radio_ravi_context", "Ravi contextual pronunciation", False, "bool",
          "Use Smart Voices on this Mac to add Persian vowels and ezafe before recording "
          "Ravi. Review the updated reference readings before broadcast.", group="Radio"),
    Field("radio_check_readings", "Check Persian readings before broadcast", False, "bool",
          "Keep the last recordings if reference speech changes. "
          "Review samples on the server with python -m karaoke.radio_checks.", group="Radio"),
    Field("radio_check_phrases", "Extra Persian test sentences", "", "text",
          "One per line. Review new samples before they become references.", group="Radio"),
    Field("radio_model_en", "English model", "fast", "str",
          "As Smart Voices names it: fast, phonon, zonos…", group="Radio"),
    Field("radio_voice_en", "English voice", "af_heart", "str",
          "One of that model's voices.", group="Radio"),
    Field("radio_speed", "Speaking speed", 1.0, "float", min=0.5, max=2, group="Radio"),
    Field("radio_intro_pace", "Next song introduction speed (%)", 92, "int",
          "Relative to the speaking speed.", min=50, max=150, group="Radio"),
    Field("radio_voice_timeout", "Wait for a sentence (seconds)", 60.0, "float", min=1, max=600,
          group="Radio"),
    Field("radio_check_seconds", "Look for something new to say every (seconds)", 30.0, "float",
          min=5, max=3600, group="Radio"),
    Field("radio_weather_timeout", "Wait for the weather (seconds)", 8.0, "float", min=1, max=60,
          group="Radio"),
    Field("record_effect", "Voice pack for recordings", "studio", "choice",
          "Starting studio vocal pack for recordings made with the player's ● button: "
          "studio = Studio Pop; warm = Warm Ballad; bright = Pop Star; stage = Live Stage; "
          "hall = Concert Hall; echo = Dreamy Echo; vintage = Warm Vintage; soft = Soft & Full "
          "(forgiving: hides a rough or shaky voice); none = raw voice. "
          "Each browser remembers what was last picked in the ● panel.",
          choices=VOICE_EFFECTS, group="Recording"),
    Field("record_autotune", "Auto-tune for recordings", "off", "choice",
          "Starting auto-tune for recordings: natural = each note lands on the song's note and "
          "the singer's vibrato stays; strong = every moment is held on the note (the robotic "
          "pop sound); follow = every note goes to the original singer's note in the singer's "
          "own octave, so even a wrong note comes out as the melody; off = as sung. The notes "
          "are the ones the original singer sings, so a song's quarter tones stay. Each browser "
          "remembers what was last picked in the ● panel.", choices=TUNE_MODES, group="Recording"),
    Field("record_help", "Help me sing", False, "bool",
          "Start recordings with the ● panel's Help me sing on: every note follows the original "
          "singer's melody, each line is moved to start with theirs, a soft harmony is added, the "
          "Soft & Full voice pack is used, and the original singer is kept faintly under the "
          "voice. For singers who aren't sure of their voice. Each browser remembers its own "
          "choice.", group="Recording"),
    Field("record_noise", "Take background noise out of recordings", "light", "choice",
          "Starting choice for what isn't the singer: the steady noise around them (a room's hum "
          "and hiss, a fan, traffic) and whatever is heard between their lines (a scratch or "
          "bump on the microphone, other voices). light = turned down, the voice stays natural; "
          "strong = taken out, silence between lines; off = kept. Each browser remembers what "
          "was last picked in the ● panel.",
          choices=NOISE_MODES, group="Recording"),
    Field("record_mic_sensitivity", "Mic sensitivity for recordings (%)", 50, "int",
          "With background noise taken out: how quiet a sung note may be and still be kept. "
          "Lower keeps only clear singing and nothing between the lines (scratches, bumps, the "
          "room); higher also keeps the softest notes. The ● panel changes it.",
          min=0, max=100, group="Recording"),
    Field("record_effect_amount", "Effect amount (%)", 100, "int",
          "How much room and echo the effect adds at first; the ● panel's Room & echo "
          "changes it. 0 = only the clearer, even voice.",
          min=0, max=200, group="Recording"),
    Field("record_voice_volume", "Recorded voice volume (%)", 100, "int",
          "How loud the recording is next to the music, when it plays and in the file.",
          min=0, max=200, group="Recording"),
    Field("record_echo_cancellation", "Reduce music picked up by the mic", True,
          "bool", "Reduces speaker music and syncs your voice with the song after recording. "
          "Weak matches keep the mic alone. With Key changed, requests device echo cancellation. "
          "Each browser remembers its own choice.",
          group="Recording"),
    Field("songs_after_end", "Go back to the songs when a song ends", True, "bool",
          "The song that was just sung is the first one there, ready to be sung again. Off: the "
          "player stays open at the start of the song.", group="Display"),
    Field("video_ahead_mb", "Load videos up to this size before the song starts (MB)", 300,
          "int", "Then the picture never waits for the network. Larger videos load while they "
          "play; the light part of the progress bar shows how much is ready. 0 = always while "
          "playing.", min=0, max=4000, group="Display"),
    Field("tv_songs_per_row", "Songs in each row on the TV", 4, "int",
          "Fewer songs have larger pictures; more fit on the screen at once.",
          min=3, max=6, group="Display"),
    Field("search_lyrics_from", "Search the lyrics from (letters)", 4, "int",
          "When you have typed this many letters, the search also finds songs by the words that "
          "are sung in them. 0 = only titles and singers.", min=0, max=20, group="Display"),
    Field("song_list_refresh_seconds", "Look for new songs every (seconds)", 4.0, "float",
          "How often the TV's song list and the guests' Add a song page show new songs and "
          "progress.", min=1.0, max=60.0, group="Display"),
    Field("skip_intro", "Skip the music before the singing", True, "bool",
          "Songs start a few seconds before the first words are sung (see below), instead of "
          "at the beginning of a long intro. Start over goes there too; ⏪ goes back into the "
          "intro.", group="Display"),
    Field("skip_intro_seconds", "Start this long before the singing (s)", 10.0, "float",
          "With the intro skipped: how many seconds of music play before the first words: the "
          "fade-in below, then time for everyone to get ready. Songs whose singing starts "
          "sooner play from the beginning.", min=0.0, max=60.0, group="Display"),
    Field("fade_in_seconds", "Fade the music in over (s)", 3.0, "float",
          "When a song starts, and on Start over, the music comes up from silence to its full "
          "volume in this time, instead of starting loud. 0 starts at full volume.",
          min=0.0, max=15.0, group="Display"),
    Field("countdown_enabled", "Count down before singing starts again", True, "bool",
          "After the intro and after each long instrumental part, the player counts down "
          "(3, 2, 1) where the lyrics are, with the next line right under it, so the singers "
          "are ready.", group="Display"),
    Field("countdown_min_gap", "Count down after breaks of at least (s)", 6.0, "float",
          "Only pauses in the singing at least this long get a countdown. Shorter pauses "
          "between lines don't.", min=2.0, max=120.0, group="Display"),
    Field("countdown_seconds", "Count down from", 3, "int",
          "Number the countdown starts at, one number per second (3 = 3, 2, 1).",
          min=1, max=10, group="Display"),
    # Background: what is behind the lyrics, in the player and in exported videos
    Field("background", "Background for all songs", "original", "background",
          "What is behind the lyrics. Choose it, also for one song only, and add your own "
          "pictures and videos with the Background button in the player.", group="Background"),
    Field("background_brightness", "Brightness", 0.4, "float",
          "0.4 = 40%. Lower makes the lyrics easier to read.", min=0.0, max=1.0,
          group="Background"),
    Field("visual_strength", "How strongly animations move with the music", 1.0, "float",
          "1 is normal; 0 only drifts.", min=0.0, max=1.5, group="Background"),
    Field("visual_width", "Detail of animations (pixels wide)", 1600, "int",
          "On computers and phones. Never more than the screen has.", min=160, max=3840,
          group="Background"),
    Field("visual_fps", "Pictures per second of animations", 60, "int",
          "On computers and phones.", min=10, max=120, group="Background"),
    Field("visual_tv_width", "Detail of animations on the TV (pixels wide)", 960, "int",
          "TVs have slow graphics. Lower this if the lyrics stutter.", min=160, max=3840,
          group="Background"),
    Field("visual_tv_fps", "Pictures per second of animations on the TV", 60, "int",
          "Lower it if the lyrics stutter on an old TV.",
          min=10, max=60, group="Background"),
    Field("visual_export_width", "Detail of animations in exported videos (pixels wide)", 960,
          "int", "They are enlarged to the size of the video. More takes longer to make.",
          min=160, max=3840, group="Background"),
    Field("background_max_height", "Largest height of your own pictures and videos", 1080, "int",
          "Larger ones are made smaller when you add them.", min=360, max=2160,
          group="Background"),
    Field("background_max_seconds", "Longest video of your own (seconds)", 60, "int",
          "It repeats until the song ends. Of a longer one, the beginning is used.", min=1,
          max=1200, group="Background"),
    Field("background_crf", "Compression of your own videos", 23, "int",
          "Lower looks better and makes larger files. 18 to 26 are sensible.", min=14, max=32,
          group="Background"),
    # Video export
    Field("export_dir", "Folder for exported videos", str(Path.home() / "Karaoke" / "videos"),
          "str", "Videos made with Save as video in the player. They stay there when a song is "
          "deleted from Karaoke.", group="Video export"),
    Field("export_height", "Video height (pixels)", 1080, "int",
          "1080 = Full HD. 720 makes smaller files faster. Videos are 16:9.", min=360, max=2160,
          group="Video export"),
    Field("export_crf", "Compression", 21, "int",
          "Lower looks better and makes larger files. 18 to 24 are sensible.", min=14, max=32,
          group="Video export"),
    Field("export_audio_kbps", "Sound quality (kbps)", 256, "int", "", min=96, max=320,
          group="Video export"),
    Field("export_title_seconds", "Show the song's name at the start for (s)", 7.0, "float",
          "0 leaves it out.", min=0.0, max=60.0, group="Video export"),
    Field("export_still_fps", "Pictures per second without a video", 30, "int",
          "For songs without a video and for slide-show videos. Others keep their own.",
          min=20, max=60, group="Video export"),
    # Web player (web.py, README "Web player")
    Field("web_url", "Web player address", "", "url",
          "Where the web player is, e.g. https://karaoke.example.com. Publish copies the songs "
          "that are ready there: anyone with the address can sing them in a browser, anywhere, "
          "without this computer. Empty: not set up.", group="Web player"),
    Field("web_background", "Background on the web player", "aurora", "choice",
          "What moves behind the lyrics there, unless you chose one of these animations for "
          "the song. Videos are not published, so songs load fast and use little space.",
          choices=WEB_BACKGROUNDS, group="Web player"),
    Field("web_publish_timeout", "Publishing: wait for the website (seconds)", 120.0, "float",
          "How long to wait for the website to take one file before publishing stops with an "
          "error. A slow upload needs longer.", min=5.0, max=900.0, group="Web player"),
    Field("web_music_kbps", "Web player: music quality (kbps)", 128, "int",
          "The web player gets its own copy of each song's music, smaller than the one here "
          "(Stem MP3 bitrate), so more songs fit in the website's storage. 0 = the same files "
          "as here.", min=0, max=320, group="Web player"),
    Field("web_voice_kbps", "Web player: singer's voice quality (kbps, one channel)", 96, "int",
          "The same for the singer's voice, which plays quietly under the music: one channel "
          "is enough. 0 = the same files as here.", min=0, max=320, group="Web player"),
    Field("web_radio_uploads", "Simultaneous radio uploads", 6, "int",
          min=1, max=12, group="Web player"),
    Field("web_auto_publish", "Publish new songs by itself", True, "bool",
          "When a song is ready, or one is changed or deleted here, the web player gets the "
          "change by itself, as Publish does. Only when the web player's address is set.",
          group="Web player"),
    Field("web_auto_publish_check_seconds", "Publishing by itself: look for changes every "
          "(seconds)", 30.0, "float", "A change is published once it has looked the same twice "
          "in a row, so a new song is on the web about a minute after it is ready.", min=5.0,
          max=3600.0, group="Web player"),
    Field("web_auto_publish_retry_seconds", "Publishing by itself: after a failure, try again "
          "after (seconds)", 600.0, "float", "For example while there is no internet. Publish "
          "tries at once.", min=30.0, max=86400.0, group="Web player"),
    Field("web_plays_check_seconds", "Plays on the web player and in Android Auto: count them "
          "every (seconds)", 300.0, "float", "Songs played there are kept on the website until "
          "this computer counts them in the Library's play counts.", min=30.0, max=86400.0,
          group="Web player"),
    Field("web_all_singer_pictures", "Singers' pictures: publish all of them", False, "bool",
          "Off: the web player gets only the pictures that anyone may share (from Wikimedia "
          "Commons) and your own; the others are from Wikipedia or Deezer under their "
          "copyright.", group="Web player"),
    Field("web_requests", "Song requests from the web player", True, "bool",
          "Visitors can ask for a song by its YouTube link. The requests are listed on the Songs "
          "page here, for you to add or dismiss. Changes when you next publish.",
          group="Web player"),
    Field("web_requests_max", "Song requests: most kept waiting", 100, "int",
          "When this many are waiting for you, the website asks visitors to try again later. "
          "Changes when you next publish.", min=1, max=1000, group="Web player"),
    Field("web_request_text_max", "Song requests: longest name or message (letters)", 200,
          "int", "Changes when you next publish.", min=20, max=500, group="Web player"),
    Field("web_request_check_seconds", "Song requests: wait for YouTube (seconds)", 5.0,
          "float", "How long the website waits for YouTube to say what a requested video is. "
          "If it doesn't answer, the request is kept with a note. Changes when you next "
          "publish.", min=1.0, max=30.0, group="Web player"),
    # Desktop app (the Karaoke menu: menu bar on macOS, next to the clock on Windows)
    Field("open_browser", "Open Karaoke in the browser when it starts", True, "bool",
          "When you start Karaoke from its icon, the Start menu or the app menu, the Songs "
          "page opens in your web browser. Not when it starts at login.", group="Desktop app"),
    Field("server_start_timeout", "Server start wait (seconds)", 60.0, "float",
          "How long the Karaoke menu waits for the server to answer after starting it before "
          "it reports a problem.", min=5.0, max=600.0, group="Desktop app"),
    Field("server_stop_timeout", "Server stop wait (seconds)", 15.0, "float",
          "How long Stop and Quit wait for the server to finish (it lets open pages "
          "disconnect and the AI worker exit) before closing it forcibly.", min=1.0,
          max=600.0, group="Desktop app"),
)

FIELDS_BY_KEY = {f.key: f for f in FIELDS}
RENAMED = {"export_brightness": "background_brightness"}  # in files of earlier versions


class SettingsError(ValueError):
    pass


def data_dir() -> Path:
    path = Path(os.environ.get("KARAOKE_DATA_DIR", Path.home() / "Karaoke")).expanduser()
    path.mkdir(parents=True, exist_ok=True)
    return path


def _coerce(field: Field, value: Any) -> Any:
    try:
        if field.kind == "car_layout":
            parts = value.split() if isinstance(value, str) else []
            if (not parts or not parts[0].endswith(":")
                    or sorted(parts) != sorted(field.default.split())):
                raise SettingsError("Start with a section and include each section and card once.")
            return " ".join(parts)
        if field.key == "radio_recorded_duets":
            names = [line.strip() for line in str(value).splitlines() if line.strip()]
            if not all(re.fullmatch(r"[a-f0-9]{16}\.mp3", name) for name in names):
                raise SettingsError("Use the first 16 lowercase SHA-256 digits followed by .mp3.")
            return "\n".join(dict.fromkeys(names))
        if field.key == "radio_recitals":
            verses = {}
            for row in str(value).splitlines():
                if not row.strip():
                    continue
                sid, _, text = row.partition("=")
                sid, text = sid.strip(), " ".join(text.split())
                if (not re.fullmatch(r"[a-f0-9]{10}", sid) or sid in verses
                        or not any(c.isalpha() and "\u0600" <= c <= "\u06ff" for c in text)
                        or not re.fullmatch(r"[\u0600-\u06ff\u200c .!…]+", text)):
                    raise SettingsError("Use each song ID once, followed by = and Persian lyrics.")
                verses[sid] = text if text.endswith((".", "؟", "!", "…")) else text + "."
            return "\n".join(f"{sid} = {text}" for sid, text in verses.items())
        if field.key == "radio_interludes":
            rows = [row.strip() for row in str(value).splitlines() if row.strip()]
            if not all(re.fullmatch(r"[a-f0-9]{10}\s+\d+(?:\.\d+)?", row)
                       and float(row.split()[1]) < float("inf") for row in rows):
                raise SettingsError("Enter a song ID and start time in seconds on each line.")
            return "\n".join(dict.fromkeys(rows))
        if field.key == "radio_listener_intro" and not str(value).strip():
            raise SettingsError("Enter a short Persian introduction for listener notes.")
        if field.key == "radio_news_times":
            if str(value).strip().lower() == "hourly":
                return "hourly"
            times = [x.strip() for x in str(value).split(",")]
            if (len(times) != 4 or times != sorted(set(times)) or
                    not all(re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]", x) for x in times)):
                raise SettingsError("Enter hourly or four increasing Atlanta times (HH:MM).")
            return ", ".join(times)
        if field.key == "radio_schedule":
            pairs = [re.fullmatch(r"\s*(\d{1,2})\s*=\s*(\d{1,3})\s*", part)
                     for part in str(value).split(",")]
            slots = [(int(p[1]), int(p[2])) for p in pairs if p]
            if (len(slots) != 5 or len(pairs) != len(slots)
                    or [h for h, _ in slots] != sorted({h for h, _ in slots})
                    or any(h > 23 or e > 100 for h, e in slots)):
                raise SettingsError("Enter five increasing hours with energy from 0 to 100, "
                                    f"for example {field.default}.")
            return ", ".join(f"{h:02}={e}" for h, e in slots)
        if field.kind == "bool":
            if isinstance(value, str):
                if value.lower() in ("true", "1", "yes", "on"):
                    return True
                if value.lower() in ("false", "0", "no", "off"):
                    return False
                raise ValueError
            return bool(value)
        if field.kind == "int":
            if isinstance(value, float) and not value.is_integer():
                raise ValueError
            out: Any = int(value)
        elif field.kind == "float":
            out = float(value)
        else:
            out = str(value).strip()
            if field.kind == "choice" and out not in field.choices:
                raise SettingsError(f"{field.label}: must be one of {', '.join(field.choices)}")
            if field.kind == "choices":
                names = [n for n in (n.strip() for n in out.split(",")) if n]
                if unknown := [n for n in names if n not in field.choices]:
                    raise SettingsError(f"{field.label}: {unknown[0]!r} is not one of "
                                        f"{', '.join(field.choices)}")
                return ", ".join(dict.fromkeys(names))
            if field.kind == "percents":
                given = [n.strip() for n in out.replace("%", "").split(",") if n.strip()]
                steps = sorted({int(n) for n in given if n.isdecimal()})
                if not all(map(str.isdecimal, given)) or len(steps) < 2 or steps[-1] > 100:
                    raise SettingsError(f"{field.label}: give at least two numbers from 0 to 100, "
                                        "with commas between them")
                return ", ".join(map(str, steps))
            if field.kind == "url":
                out = out.rstrip("/")
                if out and not re.fullmatch(r"https?://[A-Za-z0-9.-]+(:\d+)?", out):
                    raise SettingsError(f"{field.label}: an address like "
                                        "https://karaoke.example.com, or nothing")
                return out
            if field.kind in ("str", "background") and not out:
                raise SettingsError(f"{field.label}: cannot be empty")
            return out
    except SettingsError:
        raise
    except (TypeError, ValueError) as exc:
        raise SettingsError(f"{field.label}: expected {field.kind}, got {value!r}") from exc
    if field.min is not None and out < field.min:
        raise SettingsError(f"{field.label}: must be ≥ {field.min}")
    if field.max is not None and out > field.max:
        raise SettingsError(f"{field.label}: must be ≤ {field.max}")
    return out


class Settings:
    """Thread-safe settings store backed by a JSON file."""

    def __init__(self, path: Path | None = None):
        self.path = path or data_dir() / "settings.json"
        self._lock = threading.Lock()
        self._values: dict[str, Any] = {f.key: f.default for f in FIELDS}
        self.load_warnings: list[str] = []
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text("utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            msg = f"Could not read {self.path.name}; using default settings."
            log.warning("settings file unreadable, using defaults",
                        extra={"fallback": True, "path": str(self.path), "error": str(exc)})
            self.load_warnings.append(msg)
            return
        if raw.get("radio_news_brief") == "alerts or fuel":
            raw["radio_news_brief"] = "alerts"
        for old, new in RENAMED.items():
            if old in raw:
                raw.setdefault(new, raw.pop(old))
        for key in ("background", "web_background"):
            if isinstance(raw.get(key), str):
                raw[key] = RESTYLED.get(raw[key], raw[key])
        for key, value in raw.items():
            field = FIELDS_BY_KEY.get(key)
            if field is None:
                continue
            try:
                self._values[key] = _coerce(field, value)
            except SettingsError as exc:
                log.warning("invalid saved setting, using default",
                            extra={"fallback": True, "key": key, "error": str(exc)})
                self.load_warnings.append(f"{exc} — using default {field.default!r}.")

    def get(self, key: str) -> Any:
        with self._lock:
            return self._values[key]

    def __getitem__(self, key: str) -> Any:
        return self.get(key)

    def all(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._values)

    def update(self, changes: dict[str, Any]) -> dict[str, Any]:
        """Validate all changes first; apply none if any is invalid."""
        errors: dict[str, str] = {}
        coerced: dict[str, Any] = {}
        for key, value in changes.items():
            field = FIELDS_BY_KEY.get(key)
            if field is None:
                errors[key] = "Unknown setting"
                continue
            try:
                coerced[key] = _coerce(field, value)
            except SettingsError as exc:
                errors[key] = str(exc)
        if coerced.keys() & {"radio_dialogue_every", "radio_cohost_fa", "radio_voice_fa",
                             "radio_recorded_duets"}:
            proposed = self.all() | coerced
            other = proposed["radio_cohost_fa"].strip()
            same = other == proposed["radio_voice_fa"].strip()
            if (proposed["radio_dialogue_every"] and not proposed["radio_recorded_duets"]
                    and (not other or same)):
                errors["radio_cohost_fa"] = "Choose a different voice for the second presenter."
        if set(coerced).intersection({"radio_news_minimum", "radio_news_target",
                                      "radio_news_ceiling"}):
            proposed = self.all() | coerced
            if not (proposed["radio_news_minimum"] <= proposed["radio_news_target"]
                    <= proposed["radio_news_ceiling"]):
                errors["radio_news_target"] = "Choose a duration inside the bulletin limits."
        if errors:
            raise SettingsValidationError(errors)
        with self._lock:
            updated = self._values | coerced
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(updated, ensure_ascii=False, indent=2), "utf-8")
            tmp.replace(self.path)
            self._values = updated
            self.load_warnings.clear()
            return dict(self._values)

    @staticmethod
    def schema() -> list[dict[str, Any]]:
        return [
            {"key": f.key, "label": f.label, "default": f.default, "kind": f.kind,
             "help": f.help, "choices": list(f.choices), "min": f.min, "max": f.max,
             "group": f.group}
            for f in FIELDS
        ]


class SettingsValidationError(SettingsError):
    def __init__(self, errors: dict[str, str]):
        super().__init__("; ".join(f"{k}: {v}" for k, v in errors.items()))
        self.errors = errors
