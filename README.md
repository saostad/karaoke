<img src="assets/icon.svg" width="64" height="64" alt="">

# Karaoke

A local karaoke maker for Persian songs. Paste a YouTube link (or give it your music or video
files) and press **Make karaoke**. It downloads the song, removes the singer's voice, writes down the lyrics, times every
word, and shows them on screen as the song plays: the current word fills in yellow, right to left.

Everything runs on your own computer. Nothing is uploaded anywhere; the only network use is
downloading the songs you link and the AI models (once).

## How it works

| Step | What happens | Tool |
| --- | --- | --- |
| 0. Download | For links: downloads the video or audio, plus the uploader's lyrics subtitles if there are any | [yt-dlp](https://github.com/yt-dlp/yt-dlp) 2026.12.06 with its bundled Deno JavaScript runtime (YouTube requires one) |
| 1. Read | Opens the audio or video file | ffmpeg |
| 2. Split vocals | Separates the singer from the music | [python-audio-separator](https://github.com/nomadkaraoke/python-audio-separator), BS-RoFormer model |
| 3. Transcribe | Writes down the Persian lyrics from the sung parts of the singer-only track | [BuzzASR/persian](https://huggingface.co/BuzzASR/persian) (Persian Whisper-large-v3 fine-tune) via transformers. Stock Whisper via mlx-whisper or faster-whisper is selectable in Settings |
| 4. Time words | Times every word against the singer's voice and splits passages into lines at pauses | wav2vec2 Persian CTC model ([jonatasgrosman/wav2vec2-large-xlsr-53-persian](https://huggingface.co/jonatasgrosman/wav2vec2-large-xlsr-53-persian)) |

### Why these models (checked 2026-12-08)

On the isolated vocals of a 5-minute Mahasti song, cut into the same sung passages:

| Model | Result on singing |
| --- | --- |
| BuzzASR/persian | Best. All passages transcribed, repeated choruses right, closest to the real lyrics |
| Whisper large-v3 | Often answers "موسیقی" (music) instead of lyrics; needs retries; more misheard words |
| saostad/cohere-transcribe-2.0-fa / -nano-fa | Loops and mishears on singing (trained on ~134 h of read speech, no music) |

Also reviewed: Qwen3-ASR (handles singing, but Farsi FLEURS WER ≈ 30% and its aligner has no
Persian), Meta Omnilingual ASR (Persian, no timestamps), gooya-v1.4 (top of the Open Persian
ASR leaderboard but not publicly downloadable).

Machine transcription of singing still makes mistakes, so check each song. Open the
song's **✎ Lyrics** page, fix the words (or paste lyrics you found online), and press **Save &
re-time**. The app re-times your corrected text against the singer automatically. If you
already have the lyrics, put a `.txt` (one line per lyric line) or `.lrc` file next to the
song with the same name, and the transcription step is skipped.

## Install on your MacBook (M1, 16 GB)

1. Install [Homebrew](https://brew.sh) if you don't have it, then open **Terminal** and run:

   ```sh
   brew install ffmpeg uv git
   git clone <this repo> karaoke
   cd karaoke
   uv sync
   ```

2. Start the app:

   ```sh
   uv run karaoke serve
   ```

3. Open <http://localhost:8765> in Chrome or Safari.

The first song takes longer because the AI models download once (about 5 GB in total). On an
M1, expect a few minutes per song. Processing runs in the background, one song at a time,
and keeps going if you close the browser tab.

### Adding songs

- **Paste a YouTube link** in the box at the top of the Songs page and press **Make karaoke**.
  When the song is ready the player opens by itself, so you can just paste and wait. A
  playlist link adds every song in it (up to 25; videos longer than 15 minutes, such as hour-long
  mixes, are skipped with a message; both limits are in Settings → YouTube links).
  If the video has uploaded Persian subtitles, they are used as the lyrics instead of
  transcribing. On an M1, expect a few minutes from link to singing.
- **Drag and drop** files onto the Songs page, or
- Copy a whole folder of songs into `~/Karaoke/inbox` and press **Scan inbox folder**, or
- From Terminal: `uv run karaoke add ~/Downloads/persian-songs/` or
  `uv run karaoke add "https://www.youtube.com/watch?v=..."` (processes and prints the result).

Audio (`.mp3 .m4a .wav .flac .ogg .opus`) and video (`.mp4 .mkv .webm .mov`) both work.
For videos, the video plays dimmed behind the lyrics. Links download the music video (up to
720p) by default; choose audio only in Settings → YouTube links for faster downloads.

If YouTube refuses a video (age-restricted, or "confirm you're not a bot"), pick your browser
in Settings → YouTube links → **Sign in with cookies from browser** so the download uses your
YouTube login.

### Singing

Press **▶ Sing**. The **🎤 Singer** slider sets how much of the original voice you hear (0 = pure
karaoke, a little is helpful while learning a song). If the lyrics run early or late, use the
**Sync − / +** buttons; the setting is saved per song. Keyboard: Space plays/pauses, ← → jump 5 s.

## Using your Pixel phone

Your phone and laptop must be on the same Wi-Fi. On the Songs page press **📱 Use your phone**
and scan the QR code with the Pixel camera. Then you can:

- **Send a YouTube song from the phone**: in the YouTube app tap **Share → Copy link**, then
  paste it into the link box on the phone's Songs page and tap **Make karaoke**.
- **Send songs from the phone**: tap the upload area and choose music or video files on the phone.
- **Sing on the phone**: open any ready song; the phone plays the music and shows the lyrics.
- **Use the phone as a remote**: open a song on the laptop (or a TV), then on the phone open
  **Remote** to play/pause, skip, pick the next song, change the singer volume, or fix sync.
- **Show lyrics on a TV**: in Chrome on the laptop, use ⋮ → Cast… → Cast tab to a Chromecast/Google TV.

Using the phone as the **microphone** through the laptop speakers is not recommended: the
Wi-Fi delay (echo) makes it hard to sing. A cheap USB or Bluetooth karaoke microphone, or
simply singing along with no mic, works better.

The app also registers as a share target, so it can appear in YouTube's **Share** menu
directly. Android only allows that for apps installed from an `https://` address, so it needs
HTTPS in front of the app (for example `tailscale serve 8765`), then Chrome ⋮ → **Add to Home
screen** → **Install**. Over plain Wi-Fi (`http://`), use Copy link and paste.

If the phone cannot connect, macOS may be blocking incoming connections: System Settings →
Network → Firewall → allow `python`.

## Settings

Every tunable (models, language, alignment confidence, line length, …) is on the **Settings**
page, with a description and default for each. They are stored in `~/Karaoke/settings.json`.
Set `KARAOKE_DATA_DIR` to keep the library somewhere else.

If a song takes too long on your machine, choose a faster vocal model in Settings, for example
`Kim_Vocal_2.onnx` (faster, slightly less clean) instead of the default BS-RoFormer.

## For agents and scripts

The UI, the CLI and external agents use the same service and the same HTTP API
(interactive docs at <http://localhost:8765/api/docs>). `POST /api/songs/url` with
`{"url": "..."}` adds a YouTube video or playlist. An agent can transcribe a song itself
and save it with `PUT /api/songs/{id}/lyrics` using `source: "agent"`, its `model`, and the
`expected_version` it read. A stale version gets `409` instead of overwriting a human edit.
`GET /api/agent/playbook` returns the same transcription guidance text the in-app Whisper uses.
Every lyrics version stores who produced it (Whisper, aligner, you, agent, lyrics file) and
the model ID; the player and editor show it.

## Development

```sh
uv sync
uv run pytest
uv run ruff check .
```

Data lives in `~/Karaoke` (`karaoke.db`, `songs/<id>/` stems, `uploads/` with downloaded links
in `uploads/links/`, `models/`).

yt-dlp has to keep up with YouTube changes. If links stop working, update it with
`uv lock --upgrade-package yt-dlp && uv sync`.
