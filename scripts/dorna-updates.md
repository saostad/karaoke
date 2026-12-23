# Dorna speech updates on Mac Studio

The source of the Persian engine is [Smart Voices](https://github.com/saostad/smart-voices).
Its Cargo builds include the shared text, pronunciation and synthesis code. A change to the
public training examples, trainer or training configuration retrains the pronunciation model
and checks held-out accuracy. To replace an acoustic model, publish a compatible ONNX file
and update its URL, byte length and SHA-256 in `assets/persian/models.json`. Keep the
original digest for installations using the original path. Speech corrections can still use
the daily speech profile update. Keep personal corrections and listener audio private.

## Release sequence

1. Publish changes on Smart Voices main from the trusted local checkout. The Mac waits
   for successful GitHub checks. It builds the Android library from the exact local commit
   in a temporary directory. No working copy edits are included. Both voices must produce
   samples through the native interface. Tests never play through the speakers.
2. The Mac uploads the Android archive and then its receipt to the Smart Voices release.
   It checks GitHub digests and the desktop signing certificate before replacing the app,
   waits for idle playback and checks the running engine. The prior build is retained.
   The radio server watches that engine revision and regenerates speech for all players.
3. The named `dorna-android` release retains each archive by digest, independent of desktop
   installer cleanup. On a changed core, the agent updates only Readly’s `dorna.json`
   and Karaoke’s `karaoke/static/dorna.json` on main. Each update uses the prior blob
   ID to avoid overwriting concurrent edits. The usual build, signing and release jobs run.
   Pull these commits before editing the consumer projects locally.
4. Later polls verify the new signed release contents. The paired phone receives Readly
   and the locally signed Karaoke update over ADB when reachable. The TV uses its existing
   local APK sync job. Other devices use their normal app updates.

## Local configuration

The user LaunchAgent `dev.dorna.speech-update` runs a private copy of
`scripts/dorna_update.py` named `update.py` in
`~/Library/Application Support/Dorna Updates`. Use Python 3.12+, the authenticated GitHub
CLI, the configured Rust toolchain in `rust/bin` with the Android arm64 target, Android
platform tools, JDK, SDK and NDK. The job runs at login and every 900 seconds by default.
Set the interval with StartInterval in the LaunchAgent. The directory is private.
Its local `settings.json` contains the following required keys.

| Key | Installed default or source |
| --- | --- |
| projects | Parent directory of the three Git checkouts |
| api | Smart Voices loopback URL, http://127.0.0.1:7341 |
| timeout | 1800 seconds per external command |
| quit_seconds, startup_seconds | 2 and 7 seconds |
| jdk, ndk, build_tools | Absolute paths used by the Android builds |
| phone | Serial of the previously paired phone |
| readly_signer | Signing certificate SHA-256 of a trusted Readly APK |

Inspect `status.json` for the last stage, release versions and pending device state.
Failures appear in `update.log` and trigger a Mac notification. Resolve failed CI,
signing or download issues at the source. The next run rechecks the release and resumes.
The agent never replaces conflicting release assets, downgrades an installation,
uninstalls an app or clears user data.

## Persian radio speech checks

On the radio server, use the app environment and its normal data directory.
Run `python -m karaoke.radio_checks` to make private MP3s under
`radio/checks/<digest>/`. Compare the samples with the previous set. To accept
exactly those readings, run `python -m karaoke.radio_checks --approve <digest>`.
That command renders the samples again and rejects a different performance.
Then enable **Settings → Radio → Check Persian readings before broadcast**.
For future fixes, add one example per line in **Extra Persian test sentences**.

The presenter checks the real Smart Voices output on startup and on changes to
the engine revision, speech settings, scripts or references. The check covers
the greetings, station IDs, opening, two artist introductions, a Georgia sentence
and the extra examples. It compares decoded audio before mixing. Use it with
a reproducible or cached voice. Any difference, including an intentional change
in pace, requires review. This detects changes to the examples. It cannot judge
a new sentence or decide which pronunciation is correct.

A mismatch pauses new presenter recordings, including news and listener
introductions, and saves a private preview set. The presenter status lists
the changed examples. The previous recordings stay available. Review the
new set and approve its digest only after listening. The presenter rechecks
on its next pass. No review files are part of the public catalogue.
