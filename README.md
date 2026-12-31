<img src="assets/icon.svg" width="64" height="64" alt="">

# Karaoke

A local karaoke maker for Persian, English, Spanish, Portuguese and Arabic songs. Paste a YouTube link (or give it your music or video
files) and press **Make karaoke**. It downloads the song, removes the singer's voice, finds out the
language, writes down the lyrics, fixes words with the song's real lyrics, times every
word, and shows them on screen as the song plays: the current word fills in yellow, in the
direction it is read.

Everything runs on your own computer, and your songs never leave it unless you publish them to a
[web player](#web-player) of your own. The network is used to
download the songs you link and the AI models (once), and to look up each song's lyrics: its
title and artist are sent as search words to [LRCLIB](https://lrclib.net) and, if needed,
YouTube and a few lyrics websites. If the title finds nothing, up to three short pieces of the
words the AI heard are sent to one of those websites, iranian.fi. Settings → Word check turns any
of this off.

## How it works

| Step | What happens | Tool |
| --- | --- | --- |
| 0. Download | For links: downloads the video or audio, plus the uploader's lyrics subtitles if there are any | [yt-dlp](https://github.com/yt-dlp/yt-dlp) 2026.12.06 with its bundled Deno JavaScript runtime (YouTube requires one) |
| 1. Read | Opens the audio or video file | ffmpeg |
| 2. Split vocals | Separates the singer from the music | [mlx-audio-separator](https://github.com/ssmall256/mlx-audio-separator) 0.1.20 (BS-RoFormer on the Apple GPU) on a Mac; [python-audio-separator](https://github.com/nomadkaraoke/python-audio-separator) (BS-RoFormer) elsewhere or when chosen in Settings |
| 3. Transcribe | Finds out the language, then writes down the lyrics from the sung parts of the singer-only track | Language: [openai/whisper-small](https://huggingface.co/openai/whisper-small). English, Spanish, Portuguese and Arabic: [Cohere Transcribe 2](https://huggingface.co/CohereLabs/cohere-transcribe-2.0), or its small version (nano) without a graphics card. Persian: [givia/whisper-large-v3-turbo-persian](https://huggingface.co/givia/whisper-large-v3-turbo-persian) (Persian Whisper-large-v3-turbo fine-tune, v5) via transformers, in timestamp mode with the language set to Persian. Lines the word-timing model cannot hear are removed as made-up text. Stock Whisper via mlx-whisper or faster-whisper is selectable in Settings |
| 4. Check words | Finds the song's real lyrics online and writes misheard words the way they do (see [below](#fixing-misheard-words)) | The video's description; [LRCLIB](https://lrclib.net), a free lyrics database; lyrics websites |
| 5. Time words | Times every word against the singer's voice and splits passages into lines at pauses | English, Spanish, Portuguese and Arabic: [w2v-bert-2.0-music-lyrics-ctc](https://huggingface.co/mrfakename/w2v-bert-2.0-music-lyrics-ctc), which learned from songs. Persian: wav2vec2 CTC model ([jonatasgrosman/wav2vec2-large-xlsr-53-persian](https://huggingface.co/jonatasgrosman/wav2vec2-large-xlsr-53-persian)) |

### Languages

The app listens to the singer of each song to find out the language: the title says little, since
Persian songs often have English ones. It was right for all of 9 Persian, 20 English, 20 Spanish
and 7 Portuguese test songs (2026-12-09 and 2026-12-10). English, Spanish and Portuguese are
written with the same letters, so lyrics that come with a song are told apart by their most
common words ("você" is only Portuguese, "eres" only Spanish). Arabic and Persian share most
letters, so they are told apart the same way ("انت" is Arabic, "است" Persian), then by the
letters only one of them writes (ة in Arabic, گ or پ in Persian); if nothing tells, it is Persian.
Arabic songs use the English models and settings, with their own transcription prompt; they were
not measured on test songs. If it is ever wrong, choose the language on the song's **✎ Lyrics** page; if all your
songs are in one language, choose that in Settings → Transcription. A song in another language
stops with a message that says which one it seems to be. You can still type or paste its lyrics.

### English: models compared (measured 2026-12-09)

The 20 English songs of [Jam-ALT](https://huggingface.co/datasets/jamendolyrics/jam-alt), voices
split by the app. Wrong, missing and extra words, before they are checked with the real lyrics
(over a third are sounds like "ooh", or "doing" for "doin'"):

| Model | Word errors | Time per song (M1 Pro) |
| --- | --- | --- |
| **[CohereLabs/cohere-transcribe-2.0](https://huggingface.co/CohereLabs/cohere-transcribe-2.0)** (December 2026) | **19.9%** | 10 s |
| [Qwen/Qwen3-ASR-1.7B-hf](https://huggingface.co/Qwen/Qwen3-ASR-1.7B-hf) | 20.8% | 28 s |
| [CohereLabs/cohere-transcribe-2.0-nano](https://huggingface.co/CohereLabs/cohere-transcribe-2.0-nano) | 22.3% | 4 s (19 s without the GPU) |
| openai/whisper-large-v3-turbo | 23.0% | 13 s |
| openai/whisper-large-v3 | 23.1% | |

How close the times of the words are to where they are sung, with the right words in lines with
rough times, as from subtitles ([JamendoLyrics](https://huggingface.co/datasets/jamendolyrics/jamendolyrics),
5681 words, measured 2026-12-10):

| Model | Starts within 0.3 s | Starts over 1 s off | Ends within 0.3 s |
| --- | --- | --- | --- |
| **[mrfakename/w2v-bert-2.0-music-lyrics-ctc](https://huggingface.co/mrfakename/w2v-bert-2.0-music-lyrics-ctc)** (MIT) | **98.6%** | **0.4%** | **93.9%** |
| The same, without following the voice | 98.6% | 0.4% | 84.0% |
| CohereLabs/cohere-transcribe-2.0 | 97.1% | 1.0% | 92.3% |
| Cohere until version 0.1.30: every line by itself, without following the voice | 80.0% | 13.7% | 73.9% |

### Spanish and Portuguese (measured 2026-12-10)

They use the same models and settings as English: they measured best here too. Word errors
before the check with the real lyrics, voices split by the app: the 20 Spanish songs of
Jam-ALT, and 7 well-known Portuguese songs (Brazil and Portugal) with lyrics from LRCLIB:

| Model | Spanish | Portuguese |
| --- | --- | --- |
| **CohereLabs/cohere-transcribe-2.0** | **10.3%** | **10.5%** |
| Qwen/Qwen3-ASR-1.7B-hf | 14.0% | |
| openai/whisper-large-v3-turbo | 14.1% | |
| CohereLabs/cohere-transcribe-2.0-nano | 22.6% | 16.8% |
| ibm-granite/granite-speech-5.0-2b (October 2026) | 39.5% | |

Word times, with the right words in lines with rough times: for Spanish, words that started
within 0.3 s of where they are sung (JamendoLyrics, 5269 words); for Portuguese, lines that
started within 0.5 s of LRCLIB's times (5 songs whose times fit the recording):

| Model | Spanish | Portuguese |
| --- | --- | --- |
| **mrfakename/w2v-bert-2.0-music-lyrics-ctc** | **99.4%** (0.1% over 1 s off) | **97.8%** |
| CohereLabs/cohere-transcribe-2.0 | 98.6% (0.6%) | 96.7% |
| jonatasgrosman/wav2vec2-large-xlsr-53-spanish / -portuguese | 98.4% (0.7%) | 97.1% |

With the voice followed, 97.1% of Spanish words end within 0.3 s, and no countdown started
while someone sang.

- **Lines are timed together** when they are close. One by one, the words of a line were also looked
  for in the next line, and often put there.
- **Words follow the voice**: a word lasts until the singer's voice stops, so a long note isn't taken
  for a break with a countdown in it.
- The singing model takes 8 seconds per song (M1 Pro), or 34 without the GPU.

Not tested: models too large for a home computer (ishiki-asr-1.0, Nemotron-3.5-Transcribe-30B) and
Sylla-600M (GPL).

### Persian: transcription accuracy (measured 2026-12-08)

9 Persian songs with correct lyrics from [LRCLIB](https://lrclib.net), vocals split by the app.
Character error rate (lower is better):

| Setup | Errors | Time for 9 songs |
| --- | --- | --- |
| BuzzASR/persian (old default) | 24.6% | 210 s |
| BuzzASR/persian + drop lines the aligner cannot hear | 15.4% | 210 s |
| BuzzASR/persian, beam 5 | 21.9% | 1855 s |
| MohammadGholizadeh/whisper-large-v3-turbo-persian | 14.4% | 338 s |
| **givia/whisper-large-v3-turbo-persian (new default)** | **12.8%** | **~150 s** |
| givia, beam 5 | 16.1% | 508 s |
| givia, 15 s / 20 s passages | 13.9% / 13.6% | |

Beam search, shorter passages and other singing-detection levels did not help.

### Earlier comparison

On the isolated vocals of a 5-minute Mahasti song, cut into the same sung passages:

| Model | Result on singing |
| --- | --- |
| BuzzASR/persian | Best. All passages transcribed, repeated choruses right, closest to the real lyrics |
| Whisper large-v3 | Often answers "موسیقی" (music) instead of lyrics; needs retries; more misheard words |
| Persian Cohere [2B](https://huggingface.co/saostad/cohere-transcribe-2.0-fa) and [Nano](https://huggingface.co/saostad/cohere-transcribe-2.0-nano-fa), original speech checkpoints | Repeated phrases and misheard vocals in this earlier comparison |

For isolated Persian vocals, see the optional singing adapters for [Nano v2](https://huggingface.co/saostad/cohere-transcribe-2.0-nano-fa#persian-singing-adapter) and [2B](https://huggingface.co/saostad/cohere-transcribe-2.0-fa#persian-singing-adapter).
These optional PEFT weights were evaluated separately. The historical comparison above used the speech models.

Also reviewed: Qwen3-ASR (handles singing, but Farsi FLEURS WER ≈ 30% and its aligner has no
Persian), Meta Omnilingual ASR (Persian, no timestamps), gooya-v1.4 (top of the Open Persian
ASR leaderboard but not publicly downloadable).

### Fixing misheard words

The speech model often writes a word that sounds like the right one (افل for قفل). So after
transcribing, the app looks for the song's lyrics (`karaoke/lookup.py`) and matches them to what
was heard, letter by letter (`karaoke/correct.py`). What was sung, and when, still comes from the
recording; only the writing of the words comes from the lyrics. Repeated choruses the lyrics
leave out are fixed too, words that aren't in the lyrics stay as heard, and the song's own line
breaks are used on screen.

A search result is never trusted by its title: lyrics are used only if they match what was heard
(Settings → Word check). Measured 2026-12-09:

| | |
| --- | --- |
| Match of the right lyrics / of other songs' lyrics (9 Persian songs) | 0.83–0.96 / 0.04 at most |
| The same for 20 English songs | 0.64–0.99 / 0.15 at most |
| Letters wrong, as heard → fixed, compared with LRCLIB's lyrics (9 test songs) | 12.8% → 4.9% (what is left is mostly lines the model didn't hear at all) |
| Words where LRCLIB differs from the lyrics in the video's description (22 songs) | 2.3%, many of them only spelling |
| Songs found by a Persian-only title (37 well-known songs LRCLIB has) | 35 |
| Line starts compared with LRCLIB's times, as heard → fixed (median, 9 songs) | 0.22 s → 0.23 s |

LRCLIB lists Persian songs in Latin letters with varying spellings, so when a song's own title
finds nothing, the titles of other uploads on YouTube are tried.

When LRCLIB doesn't have the song, lyrics websites are searched (`karaoke/websites.py`), with the
Persian title and singer that most YouTube uploads agree on, then the Latin ones, then a few
pieces of what was heard (for English, Spanish, Portuguese and Arabic songs, only genius.com and lyricstranslate.com). The first pages found are opened and compared with what was heard, and
only the part that was sung is kept:

| Website | How a song is found |
| --- | --- |
| [iranian.fi](https://iranian.fi) | Its search: title, singer and words in the lyrics |
| [matnmusic.com](https://matnmusic.com), [biamusic.ir](https://biamusic.ir), [rozmusic.com](https://rozmusic.com), [ganja2music.com](https://www.ganja2music.com) | Their search: title and singer |
| [genius.com](https://genius.com), [lyricstranslate.com](https://lyricstranslate.com), [navahang.com](https://www.navahang.com) | The song's likely address, from the singer and title in Latin letters |

The app says who it is, follows each site's `robots.txt`, waits a second between requests, and
stops asking a site that refuses. Search engines are not used: the ones tried (Yahoo, Bing, Brave,
Mojeek, DuckDuckGo) don't allow programs or ask them to prove they are a person. Measured
2026-12-09 without LRCLIB's help:

| | |
| --- | --- |
| Songs found (the 9 test songs, all of which LRCLIB has) | 8, matching 0.86–0.96; no wrong song used |
| Songs found that LRCLIB doesn't have (2 tried) | 2, matching 0.88 and 0.91 |
| Letters wrong, as heard → fixed, compared with LRCLIB's lyrics (those 8 songs) | 11.3% → 5.0% (3.5% when fixed with LRCLIB's own) |
| Time to find a song | 5–70 s |

The song's **✎ Lyrics** page shows where the lyrics came from and every place that was fixed. If
none were found, paste them there and press **Fix words from this text**. To undo, press **Use**
next to an earlier version.

Some mistakes can remain, so check each song. To change words yourself, edit them on the **✎
Lyrics** page and press **Save & re-time**: the app uses exactly your text and re-times it against
the singer. If you already have the lyrics, put a `.txt` (one line per lyric line) or `.lrc` file next to the
song with the same name, and the transcription step is skipped.

## Install (Windows, macOS, Linux)

Karaoke installs like any other app, for your user only and without admin rights. The
download is small (about 1 MB); everything else downloads on your computer when it is first
needed, picked for that computer, into your `Karaoke` folder (`%USERPROFILE%\Karaoke` on
Windows, `~/Karaoke` elsewhere), which also holds your songs.

Download the latest release from the repository's **Releases** page. Every push to `main`
that passes CI publishes one (`v0.1.<build>`) with the Windows app and the TV app:

| File | Install | Uninstall |
| --- | --- | --- |
| `Karaoke-Setup-<version>.exe` (Windows 10/11) | Run it (if SmartScreen warns: *More info → Run anyway*). Karaoke starts and is in the Start menu. | Settings → Apps → Karaoke → Uninstall, or **Uninstall Karaoke…** in its menu |
| `Karaoke-Android-<version>.apk` | The Android TV / Google TV app and Android phones and tablets; see [Google TV / Android TV app](#google-tv--android-tv-app) | Like any Android app |

The macOS and Linux apps are not in the releases. Build them from a copy of this repository
with [uv](https://docs.astral.sh/uv/) installed; the file is then in `dist/`:

| Build | Install | Uninstall |
| --- | --- | --- |
| `uv run python scripts/make_bundle.py macos` (on a Mac) | Open the `.dmg`, drag Karaoke to Applications, then open Karaoke | **Uninstall Karaoke…** in its menu, or drag it from Applications to the Trash |
| `uv run python scripts/make_bundle.py linux` | Unpack the `.tar.gz` and run `./install.sh`. Karaoke starts and is in the app menu. | **Uninstall Karaoke** in the app menu, or `~/.local/share/karaoke/uninstall.sh` |

Uninstalling keeps your songs and settings; the Windows and Linux uninstallers offer to
delete the downloaded components too (delete the `Karaoke` folder to remove everything).

### The Karaoke menu

The computer app is the server: it processes the songs, and the browser, phones and the TV
app connect to it. It lives in the **menu bar** (macOS), **next to the clock** (Windows) or
in the **tray** (Linux), and the menu there has:

| Item | What it does |
| --- | --- |
| *Karaoke is running at http://192.168.0.10:8765/* | The state, and the address phones and the TV use |
| Open Karaoke | The Songs page in your browser (clicking the icon does this on Windows) |
| Connect a phone or TV… | The QR code and address for a phone, and whether the TV app can find this server |
| Stop server / Start server, Restart server | Stopping ends the server and the AI worker, so they use no memory or CPU; only the small icon stays (about 40 MB, no CPU) |
| Settings… | All settings, in the browser |
| Open Karaoke folder, Show logs | Your songs and settings; the logs folder for when something goes wrong (`server.log` is the server's, `karaoke.log` the menu's, `launcher.log` the first-start setup) |
| Start Karaoke when I log in | Starts it quietly at login |
| Uninstall Karaoke… | See above |
| Quit Karaoke | Stops the server and removes the icon |

Starting Karaoke again while it runs opens the browser. If something goes wrong (the port is
taken, the server stops unexpectedly), the menu says so and a notification explains it.
When Windows asks whether Python may use the network, allow **Private networks** so phones
and the TV app can connect. When macOS asks whether Karaoke may find devices on the local
network, choose **Allow** (to change it later: System Settings → Privacy & Security → Local
Network), or the TV app can't find the server. On a Linux desktop without a tray (GNOME without the
AppIndicator extension) Karaoke runs without the icon; stop it with
`~/.local/share/karaoke/karaoke.sh --quit`.

From a terminal or a script: `karaoke tray --server start|stop|restart` and
`karaoke tray --quit` control the running app (`Karaoke.exe --quit`,
`Karaoke.app/Contents/MacOS/Karaoke --quit` or `karaoke.sh --quit` in the installed app).

What downloads, and when (measured 2026-12-08 on an M1 Pro, empty caches):

| When | What | Size |
| --- | --- | --- |
| First start | [uv](https://docs.astral.sh/uv/) (installs Python and the libraries), Python 3.13, the app's own libraries and an ffmpeg (if the computer has none); a progress window (Windows) or notification (macOS, Linux) shows meanwhile | about 130 MB; the app opens about 15 s after the double-click |
| First song | The AI components, built for this computer: Apple GPU (MLX) on a Mac with Apple Silicon, NVIDIA GPU (CUDA 13.2 PyTorch) on a Windows PC that has one with a current driver, otherwise CPU | 389 MB on a Mac (30 s); over 2 GB for the NVIDIA build. Progress shows on the Songs page and the TV |
| First use of each model | The AI models (vocal separation, language, transcription, word timing) | about 5 GB for Persian songs and 7 GB more for English, Spanish, Portuguese and Arabic ones, which share their models (3 GB without a graphics card) |

On a computer without a GPU, vocals are split with htdemucs (about 3 to 4 minutes for a
5-minute song on a recent 8-thread CPU) instead of BS-RoFormer (about 9 minutes; still
used on an NVIDIA GPU, where it takes well under a minute). Settings → AI components can
force the CPU or NVIDIA build or turn off the automatic download (then press Download there).

Songs are processed in the background, one at a time, and keep going if you close the
browser tab.

### For developers

```sh
uv sync --extra ai        # the app plus the AI libraries in one environment
uv run karaoke tray       # the desktop app: the menu icon, which runs the server
uv run karaoke serve      # or only the server: http://localhost:8765
uv run pytest             # tests
uv run python scripts/make_bundle.py linux macos windows   # the installable apps, in dist/
```

The installed apps are a launcher plus the app's code: `Karaoke.exe` (`installer/
KaraokeLauncher.cs`), `Karaoke.app` and `karaoke.sh` (`launchers/karaoke.sh`) set up uv and
the app's environment in `Karaoke/runtime/app-env`, then run `python -m karaoke tray`
(`karaoke/tray.py`). The menu runs the server as a child process (`karaoke serve
--control-stdin`) that stops when told to on its stdin or when the menu goes away.

Releases (Windows and the TV app) are built by `.github/workflows/ci.yml`, which runs the tests
on Windows and Linux; run them on a Mac yourself. The Windows job builds the app, then installs
it, opens it, checks its menu icon, installs the AI components, stops and starts the server
through the menu, quits and uninstalls it (`scripts/ci_check_app.py`). The Windows installer
is Inno Setup (`installer/karaoke.iss`). The TV app is signed with the release key from the
`KARAOKE_KEYSTORE_BASE64` and `KARAOKE_KEYSTORE_PASSWORD` secrets (alias `karaoke`). Keep a
backup of that key: Android only installs an update over the TV app when it is signed with
the same key.

The app's dependencies are only the server side (`pyproject.toml` dependencies); the AI
libraries are the `ai` extra, or `ai-cuda` instead of it for the NVIDIA build on Windows. When
the app's own environment has no AI libraries, it installs them with `uv sync --frozen` into
`Karaoke/runtime/ai-<apple|cuda|cpu>` and runs the worker from there (`karaoke/runtime.py`).
ffmpeg comes from the system if installed, otherwise from the imageio-ffmpeg package.

### Adding songs

- **Paste a YouTube link** in the box at the top of the Songs page and press **Make karaoke**.
  When the song is ready the player opens by itself, so you can just paste and wait. A
  playlist link adds every song in it (up to 25; videos longer than 15 minutes, such as hour-long
  mixes, are skipped with a message; both limits are in Settings → YouTube links).
  If the video has uploaded subtitles in the language of the song, they are used as the lyrics
  instead of transcribing. On an M1, expect a few minutes from link to singing.
- **Drag and drop** files onto the Songs page, or
- Copy a whole folder of songs into `~/Karaoke/inbox` and press **Scan inbox folder**, or
- From Terminal: `uv run karaoke add ~/Downloads/persian-songs/` or
  `uv run karaoke add "https://www.youtube.com/watch?v=..."` (processes and prints the result).

### Finding songs

Type in **Find a song** above the list (computer, phone, and the phone's Remote page), or choose
**Search** at the top of the TV's song list. It looks for:

- the **title and the singer**, in either alphabet and any spelling: غربت, Ghorbat and Qorbat find the
  same song (`karaoke/search.py` compares how words sound);
- **words that are sung**, from the fourth letter on (Settings → Display). The line is shown.

To list only the songs in one language or of one singer, choose them under the search box
(computer and phone), or press **Filter** next to **Search** on the TV. There the languages are at
the top, and the singers are a list on the right, those with the most songs first: type a few
letters of a name with the keyboard on the left (either alphabet: گوگوش finds Googoosh) and OK on
the singer shows their songs. Each screen remembers its choice. Songs being prepared are always
listed. Spellings of a singer that differ only in capitals or accents count as one ("Googoosh"
and "googoosh"), and so do names with a download site in them ("Arash [www.IranMusic.Me]",
"Arash ~ UpMusic"); to fix a singer or a title, for
example a channel's name instead of the singer's, edit it at the top of the song's **✎** page
(computer and phone). When the song's lyrics were found on LRCLIB, the page offers the title and
singer listed there: **Use these** saves them.

**Singers' pictures.** A song with no picture of its own (an audio file, or a video without
artwork) shows its singer's, and so do the singers in the filters. Karaoke looks each singer up
once, in the background: on English Wikipedia first (a page about a singer or a band of that name),
then on Deezer (only an artist with exactly that name). The pictures are kept on the computer, in
the `singers` folder of the data folder. On a song's **✎** page, under the singer, **Not this
singer** removes a wrong one for good, and **Choose a picture…** uses your own. Settings → Library
→ *Find singers' pictures* turns it off. On the TV, **Clear** at the top of the filter shows all
the songs again: every language and every singer.

### Files and videos

Audio (`.mp3 .m4a .wav .flac .ogg .opus`) and video (`.mp4 .mkv .webm .mov`) both work.
For videos, the video plays dimmed behind the lyrics. Links download the music video (up to
720p) by default; choose audio only in Settings → YouTube links for faster downloads.

**Videos on a TV.** Older TVs only play H.264 video smoothly. Links are downloaded as H.264 when
YouTube has it in the same quality; any other video (AV1, VP9, HEVC, 10-bit) gets an H.264 copy
next to the song, and songs already in the library get theirs when the server starts
(Settings → Library). The original file is kept.

If YouTube refuses a video (age-restricted, or "confirm you're not a bot"), pick your browser
in Settings → YouTube links → **Sign in with cookies from browser** so the download uses your
YouTube login.

### Updates

After an update on the computer, the TV, the phones and other browsers load the new pages by
themselves the next time they show the song list. They never do in the middle of a song or while
you type.

### Home

**Pick of the day** starts the same way on the phone, computer, web player, TV and Android
Auto when they have the same songs. Use the arrow on the banner for more picks.
The four buttons under it work on the phone, computer and web player, as in Android Auto.
**DJ Mix** starts near the last song you sang and goes on with songs of a similar mood,
keeping the same singer apart; while a song plays, the mix comes after it. **Surprise me**
starts with a song you haven't sung lately, **Shuffle all** mixes everything, and
**Pick a singer** lists every singer. The first three follow the chip you chose and turn
Autoplay on. Settings → Display sets how freely DJ Mix picks and how far apart it keeps a singer.

**Dorna Radio** plays a continuous mix. The next announcement loads in advance and starts
only after the song finishes or its radio fade reaches silence. The
presenter names the station, introduces the next song and occasionally shares a story,
the time, the weather where you are and your own messages: Persian after a Persian song, English
after the others. Tap **Dorna Radio** in the player to turn the presenter off. The station's
name, the messages (one a line) and how often each thing is said are in Settings → Radio.

Pocket reads «رادیو دُرنا» in one continuous phrase by default. Raising **Dorna ping-pong
echo** switches to the separate recorded name. Changing the echo level reuses that recording.

The presenter uses the original voice takes for each mix. **Settings → Radio** controls
noise reduction, consonant clarity, peak correction and MP3 quality. Set noise reduction
and clarity to zero for the untreated voice. The same processing runs on the spoken parts
of station intros, news and listener introductions before adding music or listener audio.
The player keeps the previous set of announcements until the new set is ready.

The same schedule runs on the web, phone, TV and Android Auto. Each uses the listener's local
time. The day starts with lively music at 05:00, eases off at 11:00, picks up at 14:00, then
slows down at 18:00 and again at 21:00. The station greets you when you tune in and when the
time period changes. Under **Settings → Radio**, adjust the start hours, energy and share of the
library in each period. The station ranks songs by energy, beat strength and tempo. On
Christmas, New Year, Nowruz, Yalda and other special days it also shares a few messages for the
day, each once per session.

**Georgia news** in Settings → Radio prepares a Persian bulletin for the top of
each hour in Atlanta. Set News times to `hourly` or enter four custom times.
Players play each edition once at the first song break in the next half hour.
The opening identifies the scheduled edition even if the previous song ended late.
Every hour the studio checks the sources again, prioritizes updates within each topic,
and can reuse still-confirmed stories to fill out the bulletin. Expired reports and
old audio never fill a missing edition. The computer needs to be awake with Smart
Voices running and automatic web publishing enabled. The studio shows the copy,
sources and any outages. With too little verified material the usual presenter continues.

Between songs the presenter uses the listener's local time. The players check the
minute of the announcement, including any speech before it. For example, 2:58 is
a few minutes to three and 3:02 is a few minutes past three. Event times stay exact.

Weather warnings lead the bulletin. The forecast follows them with one source credit.
**Short forecast** defaults to a high and a comparison on editions with alerts.
Otherwise the forecast can include the current temperature, how it feels and precipitation.
**Pause between news sections** sets the longer break between topics (0.8 seconds by default).

**Sports in each bulletin** reserves room after weather warnings for one checked
game and its own introduction. The sports desk prioritizes new Georgia reports,
then rotates other results and fixtures. It uses Atlanta dates for yesterday’s
and today’s finals and for today’s and tomorrow’s schedules. An upcoming game
must start after the bulletin expires. Game scores and times must pass the
recording check. If no game qualifies, the introduction stays off air.

Georgia Athletics, MLB, State Farm Arena, Mercedes-Benz Stadium and Fixture Download
provide schedules and results. Turn off **US and international games** to keep
only Georgia teams. The event limit below applies separately to local outings
and culture. Unavailable sources appear in Settings → Radio.

The presenter introduces up to two events together, including arts, family activities
and outings from the University of Georgia calendar, Georgia State Parks and the
Persian Cultural Center of Atlanta. It varies the
activities within each edition, even when several parks offer the same event. Other
sources include Georgia Tech PARS, Georgia DNR, UGA Today, GPB and the National Weather
Service forecast. Traffic reports and transit schedules are excluded.
Only recognized facts go into the Persian templates. The studio aims for up to one
community story per five items, subject to availability. It keeps source links and
recording status in SQLite. Public players receive the finished recording and play window.

The search field and magnifying glass in Settings filter the current page by
section, setting or description. Search for **Voice inbox** to reach phone pairing.

**Listener voice notes** adds a link to the radio player and a QR code on TV.
Listeners record at `/voice` on the HTTPS web player, review their audio and grant
permission for public play. Recordings wait in private storage until this computer
collects them. In **Settings → Radio → Voice inbox** on localhost, listen through
the note, then choose **Approve for broadcast** or **Reject**. An approved message
gets a Persian introduction and can play once per player, every sixth song by default.
News takes priority. **Show all → Withdraw** removes a message from future catalogs.

On the Mac, select **Pair phone** in the [voice inbox](http://127.0.0.1:8765/#/settings?find=voice%20inbox).
Enter that one-use code in **Library → Connect voice inbox** in the Android app
on the home network. **Voice messages** shows the waiting count above the library
and on Home. Tap to preview, approve or reject. Reject deletes the private file.
A new pairing replaces the previous phone. **Disconnect phone** revokes access.
Use only a trusted home network because local HTTP does not encrypt audio or
the pairing session. The optional Telegram connection stays on the Mac.

Publication cannot recall copies already downloaded. Approved notes expire after a week.

To route the player link and QR directly to Telegram instead, connect a dedicated
BotFather token in the studio. The token stays in `radio-telegram.key` in the local
data folder. The bot uses getUpdates, accepts private voice notes and skips forwards.
Keep it exclusive to this program. Only the verified public username goes into the link.
Ask listeners to send their own recordings for possible broadcast, without personal details.

The radio prepares its next break and song in parallel, normally 90 seconds before the
fade ends or the track finishes. Change the lead time under **Settings → Radio**. The
car uses the same audio cache as its player. The other screens transfer the next two
tracks and their decoded opening directly to the player. A delayed forecast can be
left out without delaying the music.

**Next** skips straight to the next song. The presenter returns when that song finishes.
**Shorten long song intros on radio** uses the lead time set in Display.

After three minutes of music, measured from the end of any intro skip, the station looks
for a four-second pause in the isolated vocals. It fades both tracks together during the
first suitable pause in the next 30 seconds. If none fits, the song plays to its natural end.
The same timing is published automatically for all players. In **Settings → Radio**, set
**Radio song target (s)** to zero for full songs, or adjust the target, fade length, search
window and vocal threshold. Ordinary playback, recordings and source files stay intact.

The voice is made on the computer by [Smart Voices](https://github.com/saostad/smart-voices),
which has to run there with its Persian (Pocket) and English voices installed; that Persian
voice is for non-commercial use. Every sentence is spoken once and kept in `~/Karaoke/radio`, so
the phone and the web player need nothing. A name that may be said wrong is left out. The
weather comes from [Open-Meteo](https://open-meteo.com/), through the web player.

On the TV, **Dorna Radio** is at the top of Home, next to Artists; OK on **Skip** goes on to the
next song while the presenter speaks, and turning Autoplay off ends the radio. In Android Auto it
is the first tile in **Quick play** by default. Press **Dorna Radio: On** during playback to go on
without the presenter (the songs go on as DJ Mix).

**Sing again** uses this device's history. **Recently added** shows the newest songs.
The category rows and **Rediscover** spread songs and artists across rows. They refresh daily
and when the app starts. **Shuffle** gives Rediscover a fresh mix on the phone or computer.
Artists with four or more songs can be featured.

Choose a language, **Music videos**, **Audio tracks** or a length to narrow the list.
**Under 3 minutes** is the shortest set, **Quick sings** goes up to four minutes and
**Epic classics** starts at five. The categories depend on the available songs. On the web
and in the car, **From music videos** plays the audio from those songs.

### Singing

Press **▶ Sing**. The **🎤 Singer** slider sets how much of the original voice you hear (0 = pure
karaoke, a little is helpful while learning a song). Its **− / +** buttons, here, on the TV and on
the Remote page, take smaller steps when the voice is low: 0, 1, 5, 10, 15, 20, 25, 30, then every 10
(Settings → Display). If the lyrics run early or late, use the
**Sync − / +** buttons; the setting is saved per song.

**Key − / +** moves the song lower or higher, a semitone at a time (up to 6 either way), so you
sing in your own range instead of straining for the original singer's notes. The music and the
original singer move together at the same speed and lyric timing. The computer, phone and web
player remember each song's key. The TV always plays in the original key.
A recording keeps the key it was sung in. Auto-tune and
Follow the melody aim for the notes in that key, and the download has the music in it too. The
key can't change while you record, and a recording can only be continued in its own key. The
moved music comes out about 50–90 ms later (about 150 ms in the Android app, whose pages come
from the computer over plain http, where the browser's audio worklets aren't allowed: the page
does the work itself, a bigger block at a time), and the lyrics, your recorded voice and the
singer's headphones wait as long, so they all stay together.

The player works like a video player. Click to play or pause; double-click, press **F** or use
the button at the bottom right for full screen (Esc leaves it). Space plays/pauses, ← → jump
5 s. While a song plays, the buttons and the pointer hide until you move the mouse or tap the
screen (Settings → Display → Hide player controls).

An iPhone's Safari can't show a web page in full screen; there the full-screen button explains
the way to get it: **Share → Add to Home Screen**, then open Karaoke from the Home Screen. It
opens without Safari's bars, over the whole screen.

Turn the phone on its side and the lyrics turn with it: the title and the controls then lie over
the lyrics (they hide while the song plays) and the lines shrink to fit the screen's height, so
the lines before and after the one being sung stay on the screen. If the screen doesn't turn,
the phone's rotation lock is on (iPhone: Control Center; Android: Quick Settings → Auto-rotate,
or the rotate button that appears in the corner).

A song starts 10 seconds before the singer comes in, not at the beginning of a long intro, and
**Start over** goes back there; ⏪ still goes into the intro. The music fades in over the first 3
of those seconds, so it doesn't start loud; the other 7 are for everyone to get ready.
Settings → Display: Skip the music before the singing (on by default), how many seconds before it
to start, and how long the fade-in takes (0 = none).

When a song ends, the song list comes back with that song first and selected: press Enter (OK on the
TV) to sing it again, or choose another one or **Add a new song**. Full screen stays on. Settings →
Display → Go back to the songs when a song ends.

The **Autoplay** switch starts on by default. When a song ends, it plays the next one down
in the list you picked it from (search results and
filters included), and after the last one the first. Its name shows for a few seconds first, with
**Play now** and **Stop** (Stop: back to the songs). Each screen remembers whether it is on;
Settings → Display sets how it starts and how long to wait. It works on the web player and in
the phone app too.

Open **Queue** in the player to see the upcoming songs in order, including a playlist's
shuffle order. The list wraps around and stops before the current song repeats. Opening it
keeps the music playing. On the TV, use ▲ ▼ to select a song, ◀ ▶ to change pages,
OK to play the selection and Back to close the queue. **Previous** and **Next** follow that
order even with Autoplay off. If a TV shelf or search has only one playable song, the TV
continues through the library. A named playlist stays within its own songs.

On a phone or computer connected to your home Karaoke server, **Delete** asks for
confirmation before removing the current song from the library and all playlists. The
original file in the inbox stays there. The published web player includes **Queue** and hides both
**Delete** and **Play on TV**.

**A song starts as soon as its first part is here:** the music from where it starts (after the
skipped intro) plays while the rest downloads, if the rest comes fast enough to be there before
it is needed. On a slow connection it waits as long as that takes, so the song never stops
halfway.

**How often each song is sung:** a song counts as played once 30 seconds of it have played (or
all of it, if it is shorter), on every device: the computer, the phone app, the TV, the web
player and Android Auto, so one opened by mistake doesn't count. Library → **Most played** lists
the favourites first; **Least played** lists the songs never played first, the oldest first, for
a cleanup. Each song shows how often it was played and when last. A song played on the web
player or in the car is kept on your website until the computer collects it (every 5 minutes,
Settings → Web player); the car keeps the plays it makes without internet until it has a
connection again. Only which song was played and when is sent, nothing about who. Deleting a song
deletes its count.

**Playlists** (in the menu) are your own lists of songs. The Karaoke server keeps them, so the
computer, the phone app and the TV app all have the same ones: a song added on the phone is in
the playlist on the TV. Each device keeps a copy, so they still show (and can be changed) while
the server can't be reached; the changes are sent once it can. On the web player they are each
visitor's own, kept in their browser. Add a song with **＋** next to it (Library, Search) or in
the player, where you tick the playlists it goes in or name a new one. On the TV, the playlist
button in the player's controls does the same with the remote (▲ ▼ and OK), and each playlist is
a row of its songs on the TV's home screen. A playlist plays from the top or shuffled,
and autoplay goes on down it; its songs can be moved up and down, and the playlist renamed or
deleted. **✕** next to a song asks: take it out of this playlist only (it stays in the library),
or delete it from the library. A song deleted from the library, wherever it is deleted (the
Library, a playlist, the hold menu, the TV), leaves every playlist on every device.

**Touch and hold a song** (on the phone; right-click with a mouse) for its menu: sing it, play it
on the TV (while the TV app is open), add it to a playlist, share it, or delete it from the library
(asked once more first). **Share**, also in the player, sends the song's link on the
[web player](#web-player), so it opens for anyone. It needs the web player's address in
Settings. On the TV, **hold OK** on a song (or press the remote's Menu button) for the
same menu: play, tick the playlists it is in or start a new one, or delete it.

When nothing is sung for 5 seconds or more, the line that was just sung fades from the screen
and only the next lines stay, dimmed (both times are in Settings → Display).

A **⚠** next to a song's name means something about it is worth knowing, such as a part that
could not be transcribed. Click it to read it; it is also on the song's ✎ Lyrics page. The
player and the TV never show these.

A song is loaded completely, sound and video, before it starts, so it never waits for the
network. Videos over 300 MB load while they play (Settings → Display). The light part of the
progress bar shows how much is ready.

### Headphones for the singer

Press **🎧** at the bottom right of the player and choose the singer's headphones. They play the
original song with the voice at full volume, while the audience hears the music with as much of
the voice as **🎤 Singer** allows. The two need different outputs: for example a USB audio card
for the headphones and the laptop's speakers or an HDMI screen for the audience. If macOS
switched all sound to the headphones when you connected them, choose the speakers under
**Audience**. Both are kept in time with each other; if Bluetooth headphones still sound late,
press **Earlier**. It works in Chrome and Edge on the computer that runs Karaoke (open it with
**Open Karaoke**). Chrome asks for the microphone, because it shows sound outputs only to pages
that may use it; Karaoke doesn't listen. Phones and tablets don't have it (the button isn't
shown there): their browsers play all sound to the one output the phone chose, so they can't send
the original voice to the headphones and the music to the speakers at once.

### Record your singing

Press **●** next to **🎤 Singer** (or the R key), then **Start recording**. In the Android app
with headphones in (Bluetooth or wired), **●** starts recording once Android confirms the mic.
The song plays and the microphone records your voice,
with the lyrics as usual. A red **● Recording** stays on screen while it records.
While recording, tap **+** or **−** on the left meter to adjust **mic gain** in 1 dB
steps from −12 to +12 dB. Tap the number to reset to 0 dB. Each change affects only
what you sing from then on and carries through to playback and downloads.
The meter shows the adjusted level before effects. Aim for green with some yellow on
louder notes. If the dot turns red, lower the gain or move the microphone farther away.
Digital gain can't fix distortion already captured by the microphone. The **Mic sensitivity**
slider after recording controls how much quiet singing survives noise removal.
Press **■** or R to stop. Press **Play** in **Your recording** to listen.

- **Speakers** — Leave **Reduce music picked up by the mic** on and keep the
  speaker volume moderate. In the original key, Karaoke measures the delay between
  the music and the mic, reduces the sound of the speakers and room reflections,
  and lines up your voice. When **Voice synced to the song** appears, choose
  **Song + my voice** or **My voice only**. Downloads cover the recorded range.
  If the match is unreliable or too much music remains, Karaoke keeps the mic
  recording alone to avoid adding a delayed second copy of the song.
- **Headphones** — Both playback options are available immediately. Android
  checks the output when you start recording. In a browser, check **Music plays
  through headphones** before recording if you're using headphones only.
- **Voice pack**: pick a ready-made studio pack while you listen — **Studio Pop**, **Warm Ballad**,
  **Pop Star**, **Live Stage**, **Concert Hall**, **Dreamy Echo**, **Warm Vintage**, **Soft & Full**
  (the forgiving one: warm, smooth and doubled in a soft hall, so a rough or shaky voice sounds
  full and easy), or **No effects (Raw)**. Each pack combines auto-leveling, EQ & de-essing, dual-stage compression,
  analog warmth, stereo width, shaped reverb and echo tuned for singing on regular or phone
  microphones. Studio Pop keeps the lead vocal clear with light doubling and echo.
  The de-esser softens loud “s” sounds. Karaoke balances the backing track against your
  voice and gently rounds off loud peaks in both playback and downloads.
  **Room & echo** sets how much reverb, echo and doubling the pack adds (100% is
  the pack as made, up to 200%); the compression and EQ stay. **My voice** sets how loud you sit
  next to the music. The effects are on what you hear back and download, not in your headphones
  while you sing.
- **Auto-tune** puts each note you sing on the song's note. The notes are the ones the original
  singer sings (from their own track), so a song in a Persian mode keeps its quarter tones, and
  where the original sings near what you sang, their note is the one aimed for. **Natural** moves
  each note as a whole and keeps your vibrato and slides; **Strong** holds every moment on the
  note, the robotic pop sound; **Follow the melody** takes every note to the original singer's
  note, in your own voice and octave, however far off you sang it: the whole take is lined up
  with the original singer (a syllable early, late or held longer follows their note for it), and
  their slides and ornaments come with it. **Off** leaves your voice as sung. It takes about a second a song
  on a computer and a few on a phone, after the recording, and is on what you hear back and
  download.
- **✨ Help me sing** is for when your voice needs help. One switch turns on **Follow the
  melody**, moves each line you sing to start where the original singer starts it (up to 0.4 s,
  by the lyrics' lines), adds a soft harmony a third above you, uses **Soft & Full** and takes the
  background noise out. The original singer stays as loud as 🎤 Singer says. Turning it off brings
  back the choices you had.
- **Background noise** takes out what isn't you. **Take out: Light** (the setting to start with)
  turns it down and keeps your voice natural; **Strong** takes it out entirely, so there is silence
  between your lines; **Keep** leaves the recording as it is. Two kinds of noise go:
  - the steady noise around you (a room's hum and hiss, a fan, traffic), learned from the quiet
    moments of the recording;
  - whatever is heard between your lines: a scratch or bump on the microphone, someone talking, a
    door. Only moments with a sung note in them are kept, with the consonants just before and
    after. The thumps of handling the phone (below 70 Hz) are always taken out.

  **Mic sensitivity** sets how quiet a sung note may be and still be kept. Turn it down if
  sounds around you still come through, and up if your softest notes go missing. A recording
  with hardly any sung notes (speech, a whisper) is never silenced. It is done before auto-tune,
  takes a fraction of a second, and is on what you hear back and download. A scratch *while* you
  sing stays, as it is mixed into your voice.
- **Timing** adjusts your voice against the music. Speaker recordings start at
  zero after automatic alignment. Headphone recordings remember your adjustment.
- **Download** saves the same mix you hear in **Your recording** as an .m4a file
  (AAC, 128 kbps, about 3 MB for a 3-minute song). The browser or Android app encodes
  the file on your device. A browser without an AAC encoder saves a WAV instead.
- **Record again** records from where the song is now. What you sing replaces that part, so you
  can redo one line without redoing the whole song.

A recording stays in the browser only while that song is open, so download it to keep it.
Karaoke asks before you leave a recording you haven't downloaded. Headphones give the cleanest
recording, because the microphone hears only you.

Speaker cleanup runs on your device before noise removal, tuning and voice effects.
You can switch it off after recording to hear the mic without speaker cleanup.
This also turns off the backing track. Distortion and room reflections can still
come through. With **Key** changed, Karaoke can only request device echo cancellation
during recording and keeps playback mic-only.

If the microphone sends nothing but silence (another app, such as a call, is using it),
Karaoke says so instead of keeping a silent recording.

**Bluetooth earphones (AirPods and the like).** When music plays through Bluetooth, the
**Android app** connects to the headset microphone. Look for **Recording · Bluetooth mic**.
The meter starts only after Android confirms the input. If the mic disconnects, Karaoke
stops recording and keeps the part you sang. If the mic won't connect, check that calls
are enabled for the headset in Android's Bluetooth settings.

Some headsets switch to call-quality music while the mic is in use. For clearer playback,
choose **Use Phone mic instead of Bluetooth mic** in the recording panel after a take or
a failed connection, then record again. This choice lasts for the current song. On the web,
the browser and system settings control the input.

Browsers allow the microphone only on a secure page. That means the computer that runs Karaoke
(**Open Karaoke**, or `http://localhost:8765`), the web player on your website, or the **Android
phone app** (which captures the microphone and saves WAV files to Downloads natively). It isn't
available when opening the computer's plain HTTP address in another device's browser.
Settings → Recording sets the effect, effect amount, auto-tune, background noise, mic sensitivity, Help me sing and voice volume a new recording
starts with.
Each browser remembers what you last chose.

### Background

The **Background** button (the picture icon at the bottom right of the player) changes what is behind
the lyrics:

- **Original**: the song's own video, or its cover.
- **Aurora, Glow, Pulse, Stars**: animations that move with the music you hear, also with the singer if
  **🎤 Singer** is up: northern lights, big soft lights that drift, rings flowing out of a light, and
  flying through stars. They swell with the music rather than jump with every beat, and the first three
  are soft, so they are drawn small and enlarged: smooth at 60 pictures a second, also on a TV. (Songs
  that had Waves, Bars or Ring of earlier versions show Aurora, Glow and Pulse.)
- **Plain**, or **Add your own**: a picture (JPEG, PNG, WebP) or something that moves (a GIF or a video).
  Videos repeat without sound; of one longer than a minute the first minute is used.

The choice is for this song; **Use for all songs** makes it the one for every song. On the TV, the last
button of the control bar goes to the next background. The phone's **Remote** page can change it too. How
bright it is, how strongly the animations move and how detailed they are is in Settings → Background.

**Screen mirroring to a TV** (AirPlay from an iPhone, or casting a phone's screen) shows the picture a
couple of seconds late. At the bottom of **Background**, delay the sound until it matches the lyrics on
the TV; about 2 s is a good start. The Background button turns green while the sound is delayed. The
delay is for this visit only, so the sound isn't left late when you sing on the phone again.

How it works: the server measures how loud each pitch range is, once per song, for the music and the
voice (`karaoke/visuals.py`). The player draws from that on the graphics chip
(`karaoke/static/visuals.js`), so it stays light on a TV, and exported videos get the same pictures.

### Save a song as a video

Set **🎤 Singer**, **Sync** and the **Background** the way you like them, press **⤓ Save as video** at the bottom right of
the player, then **Make video**. You get an MP4 that plays on any computer, phone, TV or USB stick,
without Karaoke: the background, the music with the singer as loud as you chose, and the same
lyrics, countdowns and breaks as in the player. Press **Download** to save it on the device you are
using; it is also in the `Karaoke/videos` folder on the computer that runs Karaoke, and stays there
if you delete the song.

It takes about 10 seconds per minute of song (1080p, Apple M1 Pro) and 3 MB (a still picture) to 20 MB per minute. You can
leave the page or sing another song meanwhile. Size and quality are
in Settings → Video export.

How it works: `karaoke/screens.py` writes what the player would show at each moment as subtitles
(tests compare it with the player's own code), and one ffmpeg run draws them into the picture and
mixes the sound (`karaoke/export.py`).

## Web player

Your songs can also be on a website of your own, so you and your friends can sing them anywhere: on
a phone, a computer or a TV's browser, without the Karaoke computer. Send someone the address and
they can find songs (by title, singer or lyrics, and by language and singer), sing them with the
voice as loud as they like, move the lyrics in time and choose the background. What they change is
kept in their own browser. Songs can't be added or changed there, but visitors can ask for one.

Only what the player needs is on the website: the music, the singer's voice, the timed lyrics and
the song's picture, and the singers' pictures that anyone may share (from Wikimedia Commons, and
your own; Settings → Web player → *publish all of them* adds those from Deezer and Wikipedia's
others, which are under their owners' copyright). No videos: behind the lyrics an animation moves with the music (Settings → Web
player → Background), so songs load fast. A song is about 16 MB.

**Publish** in Settings → Web player copies the songs that are ready to the website. It sends only
what changed since the last time, and removes songs you deleted here.

Once the web player's address is set, Karaoke also publishes **by itself**: when a song becomes
ready, or you change or delete one (or a setting the website uses), the change is on the website
about a minute later. It looks every 30 seconds and publishes once the change has stayed the same
for one look, so a song still being finished goes once. If it can't (no internet, say), Settings
→ Web player and the Songs page say why, and it tries again after 10 minutes; **Publish** tries at
once. **Publish new songs by itself** in Settings → Web player turns it off, and the next two
settings change how often it looks and waits.

**Song requests**: on the website, **🎵 Request a song** takes a YouTube video's link, with a name
and a message if they like. The website checks with YouTube that the video exists, and says so if
the song is there already. Requests wait in the bucket, where other visitors can't see them. Your
Songs page here lists them, with who asked and when: **Add** makes the karaoke as a pasted link
does, **Dismiss** removes the request. Settings → Web player turns requests off and sets how many
may wait (when that many do, the website asks visitors to try later) and the longest name or
message; these change when you next publish.

The website is a Cloudflare Worker with an R2 bucket (`karaoke/cloudflare/`). Cloudflare R2's free
tier holds 10 GB and doesn't charge for downloads (checked 2026-12-11). The website gets its own,
smaller copy of each song's music: the music at 128 kbps and the singer's voice at 96 kbps in one
channel (Settings → Web player; made once, kept next to the songs as `web-*.mp3`), about 8 MB a
song, so about 1,200 songs fit in the free 10 GB. Every push
to `main` deploys the pages from GitHub (the `web` job in `.github/workflows/ci.yml`, with Wrangler
4.173.1). The songs go from the Karaoke computer straight to the website: it accepts them only with
the key in `Karaoke/web-publish.key`, which Karaoke makes the first time and the Worker has as its
`PUBLISH_KEY` secret. No Cloudflare password is kept on the computer.

To set one up:

1. In Cloudflare, turn on R2 and create a bucket named `karaoke-songs`.
2. Create an API token from the **Edit Cloudflare Workers** template, for your account and the
   domain (zone) the player will be on.
3. In the GitHub repository's Settings → Secrets and variables → Actions, add:
   - the secrets `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID`;
   - the secret `WEB_PUBLISH_KEY`, made from the computer's key with
     `gh secret set WEB_PUBLISH_KEY < ~/Karaoke/web-publish.key` (Karaoke makes the key when it
     starts);
   - the variable (or secret) `WEB_DOMAIN`, for example `karaoke.example.com`.
4. Push to `main`. When the `web` job is done, put `https://` and that address in Settings → Web
   player address, then press **Publish**.

To try it on the computer: `python -m karaoke.web pages karaoke/cloudflare/public`, then
`npx wrangler dev` in `karaoke/cloudflare` with `PUBLISH_KEY=…` in a `.dev.vars` file there (the
same as `Karaoke/web-publish.key`), and `http://127.0.0.1:8787` as the address.

## Using your Android phone

Install `Karaoke-Android-<version>.apk` from the Releases page on the phone. It finds the server by
itself on the same Wi-Fi (allow it to find nearby devices when Android asks). Then you can:

- **Send a YouTube song**: in the YouTube app tap **Share → Karaoke** (under More if it isn't
  listed), or copy the link and paste it in the app. The server downloads it and makes the karaoke.
- **Send music or video files** that are on the phone.
- **Play a song on the TV** by opening Karaoke on the TV and tapping **Play on TV** in the
  player or the menu that opens when you hold a song. Sending from the player stops playback
  on the phone and opens **Remote** once the command reaches the TV. The TV starts the song
  from its usual starting point. The **📺** shortcut in the song list can also play on the
  computer when only the computer is available.
- **Sing on the phone**: tap **▶ Sing here**.

Without the app, the same pages work in the phone's browser: press **📱 Use your phone** on the
Songs page and scan the QR code. If the computer is on two networks (Wi-Fi and a cable), the box
has a code for each; use the one the phone can open.

Using the phone as the **microphone** through the computer speakers is not recommended: the
Wi-Fi delay (echo) makes it hard to sing. A cheap USB or Bluetooth karaoke microphone, or
simply singing along with no mic, works better.

If the phone cannot connect, macOS may be blocking incoming connections: System Settings →
Network → Firewall → allow `python`.

## In the car (Android Auto)

Android Auto shows every song on your web player (see "Web player"), so it needs one: the phone app
learns its address from Karaoke on the computer when it connects (or set it in **🚗 Songs for the
car**). While Android Auto is open it asks the web player every 2 minutes whether its songs changed,
so a song published on the computer shows up in the car by itself. A song streams when you pick it
and is kept on the phone as it plays, so it is never downloaded twice (up to 6 GB; past that the
ones played longest ago go first). Songs that play without the internet have a "downloaded" mark;
the Library tab has them together under **Without internet**.

To have songs for drives without internet before playing them, open **🚗 Songs for the car** on the
phone (on the Songs page, or on the app's "still looking" screen when you are away from home): tick
the songs to download (**Download all** downloads all of them), untick one to remove it. About 11 MB
a song; one played before comes from the phone's cache, not the internet. Downloaded songs are
brought up to date when the web player's songs change: lyrics fixed on the computer and published
come along, songs taken off the web player stay and say so. **Clear cache** there removes the songs
kept from playing (downloaded ones stay).

By default, **Home** starts with **Quick play**. Its first cards are **Dorna Radio** (when
enabled), **DJ Mix**, **Surprise me** and **Shuffle all**. **Pick of the day** follows,
then **Pick a singer** and the other categories. Radio also stays at the top of **Recents**.

To return to Dorna Radio even after playing other songs, turn on **Settings → Android Auto →
Resume radio when the car starts** on the home server. The phone keeps the radio song and
position locally. The switch defaults to off, which keeps normal last-played behaviour.
Enable **Start music automatically** in Android Auto on the phone. Android Auto decides
when to ask Karaoke to play. The app waits for that request.

Open **Settings → Android Auto → Home layout** on the home server. Drag a heading to move
the entire section, drag a card to another position or section, or tap an item and then its
destination. Drop a card on a heading to put it last in that section. **Reset** restores
the default order. Changes save immediately and reach the car after publishing and the
phone's next catalogue refresh. Pick numbers refer to the new suggestions each day.
Playlists and languages each move together. Only slot names are published.
Android Auto determines the card size and how many rows fit.
While you browse, the song title stays still so changing lyrics don't interrupt scrolling.
Lyrics return when the car reports leaving the list, when the track changes, or after ten
seconds if the car keeps the list open (`car_browse_hold_ms` in the Android app's config.xml).

When the phone app syncs playlists with the computer, it saves their
names and song IDs on the phone for Android Auto. Only songs available in the car appear.
The playlist names and membership stay off the public website.

In the car, open **Karaoke** in Android Auto. A song plays the music with the
singer's voice (**Singer louder / quieter** on the car's screen; it starts at 15% and remembers what you
choose). Picking a song plays the list from there, one after another. "Play *song* on Karaoke" works
by voice too. Android Auto draws a music app's screen itself, so the lyrics are shown where it shows a
song's name and picture: the line being sung is the title, and the picture is a card with that line and
the next one. Watch the road: let a passenger read.

Android Auto lists apps from outside the Play Store only once its **Unknown sources** setting is on:
on the phone, open Android Auto's settings, tap **Version** ten times, then ⋮ → **Developer settings →
Unknown sources**.

How it works: `tv-app/app/src/main/java/com/karaoke/tv/car/` (Media3 1.11.1, checked 2026-12-11). One
player reads both files of a song and gives each its own audio output, so they stay together when
paused or moved; the voice's output is turned to the singer's level. Tests: `./gradlew testDebugUnitTest`
(the song list, downloading, and timing the lyrics), and on a phone or emulator `./gradlew connectedDebugAndroidTest`
(the player as Android Auto uses it).

## Google TV / Android TV app

`tv-app/` is a small Android app for TVs and phones (the phone part is above). Open it and it finds the Karaoke server on your network
by itself and shows the server's TV screen (`/?tv=1`). Nothing is typed or set up: the TV
looks two ways at once until the server answers (mDNS / DNS-SD for `_karaoke._tcp`, and a
UDP broadcast on port 48765 that the server answers with its port), so it works on networks
that drop one of them, and the server can run on any port. If the server stops or moves to
another address, the TV goes back to looking and reconnects by itself.

On a phone the app is a music player: lock the phone or switch to another app while a song
plays and it goes on, and with autoplay on, the next songs too. The notification and the lock
screen show the song with ⏮ ❚❚/▶ ⏭ (so do the headphones' buttons); open the app again and
the lyrics and the background are where the song is. Android asks once whether Karaoke may show
notifications; without them the song still goes on, but the buttons don't show. A song paused
this way stays there for 10 minutes. While you record your singing, leaving the app stops the
recording and pauses the song (the microphone stops).

The Android TV home screen starts with a playable **Pick of the day**. Press ◀ ▶ for more
of today's mix, then ▼ to browse the Home categories, languages and playlists. Use ◀ ▶
within any row. **Sing again** uses recent plays on this TV, including local history when
connected to an older server.

Each singer has one horizontal row. **Artists** jumps to the singer rows, and **All songs**
jumps straight to the full catalogue. Use **Filter** for a specific
singer or language. Clear the filter to return to the discovery rows.

Android TV and Android Auto build the categories in `Discovery.kt`. The TV draws the rows in
`TvHome.kt`. The browser screens use the same rules in `home.js`. The server page
(`viewTvLibrary` in `app.js`) supplies the catalogue and handles Search, Filter, Add song
and playback. Browsers and older apps without the native home screen use the page's own grid.

On the TV, leaving the app (Home, another app, the screen going off) pauses the song, and
nothing plays in the background or starts until you're back; press OK to go on. A song also
pauses while the app has lost the server. If the TV is ever too busy to
keep up, the song goes on from where it should be (with a short note on screen) instead of
falling behind.

| Remote button | What it does |
| --- | --- |
| D-pad + OK on the song list | ◀ ▶ browse one row. ▲ ▼ change rows and remember your place in each. OK starts the song. Four cards fit across by default (Settings → Display allows 3 to 6). |
| ▲ from the daily pick | Reach **Search**, **Filter**, **Add song**, **All songs** and **Artists**. Press ◀ from the daily pick for a shortcut to **Add song**. |
| OK held on a song (or Menu) | Its menu: Play, Add to playlist, Delete from the library |
| OK | Play / pause |
| ◀ ▶ (or ⏪ ⏩) | Back / forward 10 s |
| ▲ ▼ | Show controls for Start over, Previous, seek, play/pause, Next, singer, sync, background, Autoplay, Queue and playlists |
| Back | Close the control bar, then back to the song list; far down in the list, up to the first song |

**Guests can add songs from the TV.** Choose **Add song** at the top (or **Add a new song**
in an empty library) and scan the QR
code with a phone on the same network. It opens a page on the server (`/add`) to paste a YouTube
link; the song joins the queue, and the page and the TV show its progress. The page has no
settings, editing or deleting, but it is not a lock: anyone on your network can open the other
pages too. Karaoke doesn't open anything to the internet. Chrome normally opens home-network
addresses without a warning; a phone set to warn about private sites too (Chrome → Settings →
Privacy and security → Always use secure connections) asks first: tap **Continue to site**.

The phone remote keeps working alongside the TV remote. If the TV still hasn't found the
server after a few seconds, it says what to check (Karaoke running on the computer, both on
the same network) and keeps looking. Only on a network that blocks both ways can you type
the address instead (TV: **Enter the address**; computer: Karaoke's menu → Connect a phone or
TV), and that's when the computer's Songs → 📱 Use your phone box shows that the TV can't
find it, and why.

**Install from a release:** download `Karaoke-Android-<version>.apk` from the Releases page. On
the TV, open it with a file manager or the Downloader app and allow *Install unknown apps*
for that app when asked; or from a computer (TV in Developer options with network debugging
on): `adb connect <tv-ip>:5555`, then `adb install -r Karaoke-Android-<version>.apk`. Later
releases install over it. A build you make yourself is a separate app (`com.karaoke.tv.debug`,
next to the real one, with its own settings), so it can be tried without touching the one you use.

Build and install it yourself (TV in Developer options with network debugging on):

```sh
cd tv-app
JAVA_HOME=$(/usr/libexec/java_home -v 17) ./gradlew assembleDebug
adb connect <tv-ip>:5555        # accept "Allow USB debugging?" on the TV
adb install -r app/build/outputs/apk/debug/app-debug.apk
```

The icons of all the apps are drawn in `assets/` (`icon.svg`, the one-color `menu-icon.svg` for
the macOS menu bar, and `tv-banner.html` for the TV home screen); after changing one, run
`uv run python scripts/render_icons.py` (on a Mac with Chrome) to remake the icon files.

Built with Android Gradle Plugin 9.5.3, Gradle 9.9.3, compileSdk/targetSdk 37, minSdk 24
(checked 2026-12-08). Tested on a Sony BRAVIA (Android TV 9, 2 GB).

## Settings

Every tunable (models, language, alignment confidence, line length, …) is on the **Settings**
page, with a description and default for each. They are stored in `~/Karaoke/settings.json`.
Set `KARAOKE_DATA_DIR` to keep the library somewhere else.

When a line is finished, it glides up and the next one grows into its place, in the player and in
exported videos. Settings → Display → **Scroll to the next line in (ms)** sets how fast (0 = at once).
If the computer is set to reduce motion, the lines only fade.

After the intro and after every long instrumental part, the player counts down 3, 2, 1 where
the lyrics are, with the next line right under it, so the singers are ready (on the computer
and the TV). Turn it off or tune it under Settings → Display: **Count down before singing
starts again**, **Count down after breaks of at least (s)** (default 6 s, so the short
pauses between lines don't get one) and **Count down from** (default 3).

The AI steps run in a separate worker process (Settings → Device → **Run AI steps in a
separate process**). The worker starts when a song needs processing, handles every queued
song, and exits when the queue is empty, so the app itself stays at about 50 MB and never
loads PyTorch, MLX or the models. Inside the worker, each model is unloaded as soon as its
step finishes (**Free AI models from memory after each step**). While a song is processing,
the worker peaks at about 7 GB during vocal separation (measured on an M1 Pro). If the worker
crashes, the song shows an error and the app keeps running; if the app is stopped, the worker
stops with it.

On a Mac, vocals are split with BS-RoFormer running natively on the Apple GPU (MLX). Measured
2026-12-09 on an M1 Pro, models already downloaded. Quality is the SDR (higher is better) on the
7-second clips of the MUSDB18 test songs. "Solos" is how much of the music between the sung parts
of three Persian songs ended up in the voice track, and so was missing from the karaoke (lower is
better):

| Separator | Time for 5 min | Voice | Music | Solos |
| --- | --- | --- | --- | --- |
| **roformer-mlx, BS-RoFormer 368** (default on a Mac) | 115 s | 11.6 dB | 16.9 dB | −33 to −62 dB |
| roformer-mlx, Mel-Band RoFormer (Kim) | 66 s | 11.4 dB | 16.6 dB | −14 to −20 dB |
| demucs-mlx, htdemucs_ft (default before) | 14 s | 8.5 dB | 13.7 dB | −24 to −45 dB |

A whole 5-minute song (download, split, transcribe, time words) takes about 3 minutes. For speed,
choose demucs-mlx in Settings → Vocal separation. The first song downloads the model (640 MB).

## For agents and scripts

The UI, the CLI and external agents use the same service and the same HTTP API
(interactive docs at <http://localhost:8765/api/docs>). `POST /api/songs/url` with
`{"url": "..."}` adds a YouTube video or playlist. An agent can transcribe a song itself
and save it with `PUT /api/songs/{id}/lyrics` using `source: "agent"`, its `model`, and the
`expected_version` it read. A stale version gets `409` instead of overwriting a human edit.
`GET /api/agent/playbook` returns the same transcription guidance text the in-app Whisper uses,
for each language.
Every lyrics version stores who produced it (Whisper, aligner, you, agent, lyrics file) and
the model ID; the player and editor show it.

## Development

See [For developers](#for-developers) for setup. Checks: `uv run pytest` and
`uv run ruff check .`.

Data lives in `~/Karaoke` (`karaoke.db`, `songs/<id>/` stems, `uploads/` with downloaded links
in `uploads/links/`, `models/`).

yt-dlp has to keep up with YouTube changes. If links stop working, update it with
`uv lock --upgrade-package yt-dlp && uv sync --extra ai` (the installed app and the AI components
pick up the new lock file on their next start).

## License

Karaoke's own code is under the [MIT license](LICENSE): use, change and share it freely, and keep
the copyright notice.

The font in exported videos, [Vazirmatn](https://github.com/rastikerdar/vazirmatn) 33.003, comes with
the app under the [SIL Open Font License](karaoke/fonts/OFL.txt).

What the app downloads to your computer is not part of it and has its own terms. Most of it is as
free as MIT; these are not (checked 2026-12-09):

| Component | License |
| --- | --- |
| ffmpeg (from `imageio-ffmpeg`), mutagen (used by yt-dlp) | GPL |
| pystray, zeroconf, soxr | LGPL |
| [diffq](https://github.com/facebookresearch/diffq) (installed with `audio-separator`) | CC BY-NC 4.0: **not for commercial use** |
| [givia/whisper-large-v3-turbo-persian](https://huggingface.co/givia/whisper-large-v3-turbo-persian), the Persian speech model | CC BY 4.0: credit its authors |

The voice-removal models have their own terms, too; check them before any commercial use. Songs and
lyrics belong to their owners: the license covers none of them.
