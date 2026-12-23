"""Background worker that runs the processing steps for one song at a time.

Steps: download -> extract -> separate -> transcribe -> correct (fix misheard words with the
song's real lyrics) -> align. Every step's status, timing, error and
details are stored in the database so the UI (or an agent) can see exactly where a song is.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

import numpy as np
import soundfile as sf

from . import align as align_mod
from . import correct, download, language, lookup, media, memory, separate, transcribe
from .db import STEP_NAMES, VersionConflict
from .device import torch_device
from .lyrics import Lyrics, from_lrc, from_plain_text, split_for_display
from .service import SUPPLIED, Service
from .websites import Web, site_of, sites_for

log = logging.getLogger(__name__)
STEPS = STEP_NAMES
# Lyrics from a website ("web") are named after the site.
REFERENCE_LABEL = {"lrclib": "LRCLIB", "video": "the video's description",
                   "human": "you", "agent": "an agent"}
NO_SINGING = ("No singing was recognized. Check the audio, or add the lyrics as text in the "
              "editor.")
ESTIMATED = "estimated timing"  # lyrics note: word times spread evenly, alignment pending


class StepError(Exception):
    """Failure with a message that is safe to show to the user."""


class WorkerProcess:
    """A `python -m karaoke.worker` child process; see karaoke/worker.py for the protocol."""

    def __init__(self, python: str = sys.executable):
        # Lifeline: the worker watches the read end of a pipe and exits when it hits
        # end-of-file, which happens as soon as this server process dies, however it dies.
        r, self._lifeline = os.pipe()
        # UTF-8 mode: Persian text in the worker's stdio and logs on every OS (Windows
        # would otherwise use its ANSI code page).
        # The worker may run from another environment (the AI components); PYTHONPATH finds
        # this copy of the app's code wherever it is installed.
        code = str(Path(__file__).resolve().parent.parent)
        paths = [code, *filter(None, os.environ.get("PYTHONPATH", "").split(os.pathsep))]
        env = os.environ | {"PYTHONUTF8": "1",
                            "PYTHONPATH": os.pathsep.join(dict.fromkeys(paths))}
        extra: dict = {}
        if os.name == "nt":  # Windows can't pass file descriptors; it inherits one handle
            import msvcrt

            handle = msvcrt.get_osfhandle(r)
            os.set_handle_inheritable(handle, True)
            extra["startupinfo"] = subprocess.STARTUPINFO(
                lpAttributeList={"handle_list": [handle]})
            # no console window of its own when the server runs from the Karaoke menu
            extra["creationflags"] = subprocess.CREATE_NO_WINDOW
            env["KARAOKE_LIFELINE_HANDLE"] = str(handle)
        else:
            extra["pass_fds"] = (r,)
            env["KARAOKE_LIFELINE_FD"] = str(r)
        try:
            self.proc = subprocess.Popen(
                [python, "-m", "karaoke.worker"], stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, text=True, encoding="utf-8", env=env, **extra)
        except OSError:
            os.close(self._lifeline)
            raise
        finally:
            os.close(r)
        log.info("worker process started", extra={"pid": self.proc.pid, "python": python})

    def run(self, song_id: str, from_step: str) -> str | None:
        """Process one song; returns its final status, or None if the worker died."""
        try:
            self.proc.stdin.write(json.dumps({"song_id": song_id, "from_step": from_step}) + "\n")
            self.proc.stdin.flush()
            line = self.proc.stdout.readline()
        except (BrokenPipeError, OSError):
            return None
        if not line:
            return None
        return json.loads(line).get("status")

    def close(self, timeout: float) -> int | None:
        """Ask the worker to exit (end of its job list) and return its exit code."""
        try:
            self.proc.stdin.close()
        except OSError:
            pass  # already gone; the exit code below says how it ended
        try:
            code = self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            log.warning("worker did not exit in time; killing it",
                        extra={"fallback": True, "pid": self.proc.pid, "timeout": timeout})
            self.proc.kill()
            code = self.proc.wait()
        os.close(self._lifeline)
        log.info("worker process exited", extra={"pid": self.proc.pid, "exit_code": code})
        return code


class Pipeline:
    def __init__(self, service: Service):
        self.svc = service
        self.db = service.db
        self.q: queue.Queue[tuple[str, str]] = queue.Queue()
        self._pending: dict[str, str] = {}
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._runtime = None
        service.attach_pipeline(self)

    @property
    def runtime(self):
        """The AI components (installed on demand); created on first use, server side only."""
        if self._runtime is None:
            from .runtime import Runtime

            self._runtime = Runtime(self.svc.settings)
        return self._runtime

    @runtime.setter
    def runtime(self, value) -> None:  # tests put a fake here
        self._runtime = value

    # queueing ------------------------------------------------------------------------
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        # Resume songs interrupted by a restart.
        for song in self.db.songs():
            if song["status"] in ("queued", "processing"):
                first = next((s["name"] for s in self.db.steps(song["id"])
                              if s["status"] not in ("done", "skipped")), "align")
                self.enqueue(song["id"], first)
        self._thread = threading.Thread(target=self._run, name="pipeline", daemon=True)
        self._thread.start()
        threading.Thread(target=self.prepare_videos, name="videos", daemon=True).start()

    def prepare_videos(self) -> None:
        """Songs from before Karaoke converted videos for TVs (or with the setting changed)."""
        for song in self.db.songs():
            if song["status"] == "ready" and song["has_video"] and \
                    Path(song["source_path"]).is_file():
                self._prepare_video(song["id"])

    def _prepare_video(self, song_id: str) -> str:
        """The song is fine without the copy, so a failure is a warning next to its name."""
        try:
            return self.svc.prepare_video(song_id)
        except (media.MediaError, OSError) as exc:
            if self.db.song(song_id) is None:
                return "deleted"  # meanwhile
            log.warning("video not converted; playing the original",
                        extra={"fallback": True, "song_id": song_id, "error": str(exc)})
            self._add_notice(song_id, "The video could not be converted for TVs. The original "
                             "is shown instead and may stutter there.")
            return "failed"

    def enqueue(self, song_id: str, from_step: str = "extract") -> None:
        with self._lock:
            prev = self._pending.get(song_id)
            if prev is not None:  # already queued: widen to the earlier step
                if STEPS.index(from_step) < STEPS.index(prev):
                    self._pending[song_id] = from_step
                return
            self._pending[song_id] = from_step
        start = STEPS.index(from_step)
        for name in STEPS[start:]:
            self.db.set_step(song_id, name, "pending", detail={})
        self.db.update_song(song_id, status="queued", error=None)
        self.q.put((song_id, from_step))

    def run_now(self, song_id: str, from_step: str = "extract") -> None:
        """Run synchronously (CLI)."""
        self._process(song_id, from_step)

    def _take(self, block: bool) -> tuple[str, str] | None:
        """Next queued (song_id, from_step), or None when not blocking and nothing is queued."""
        while True:
            try:
                song_id, _ = self.q.get(block=block)
            except queue.Empty:
                return None
            with self._lock:
                from_step = self._pending.pop(song_id, None)
            if from_step is not None:
                return song_id, from_step

    def _run(self) -> None:
        while True:
            self._run_job(self._take(block=True))

    def _run_job(self, job: tuple[str, str]) -> None:
        if self.svc.settings["worker_process"]:
            self._run_batch_in_worker(job)
            return
        if not self.runtime.builtin():
            log.error("in-process mode needs the AI libraries in the app's environment",
                      extra={"song_id": job[0]})
            self._fail_song(job[0], "The AI components are installed separately, so they "
                                    "can only run in a separate process. Turn on Settings "
                                    "→ Device → Run AI steps in a separate process.")
            return
        try:
            self._process(*job)
        except Exception as exc:  # last-resort guard so the pipeline thread never dies
            log.error("pipeline crashed", extra={"song_id": job[0]}, exc_info=True)
            self._fail_song(job[0], f"Processing stopped unexpectedly "
                                    f"({type(exc).__name__}). See the server log.")

    def _run_batch_in_worker(self, job: tuple[str, str] | None) -> None:
        """Run this song and any queued after it in one worker process, then let it exit."""
        worker = None
        try:
            while job is not None:
                song_id, from_step = job
                if worker is None:
                    from .runtime import RuntimeSetupError

                    try:  # installs the AI components the first time (minutes)
                        python = self.runtime.ensure()
                    except RuntimeSetupError as exc:
                        log.error("AI components unavailable", extra={"song_id": song_id})
                        self._fail_song(song_id, str(exc))
                        job = self._take(block=False)
                        continue
                    try:
                        worker = self.spawn_worker(python)
                    except OSError as exc:
                        log.error("could not start worker process",
                                  extra={"song_id": song_id, "error": str(exc)}, exc_info=True)
                        self._fail_song(song_id, "Could not start the processing worker. "
                                                 "See the server log.")
                        job = self._take(block=False)
                        continue
                if worker.run(song_id, from_step) is None:  # worker died mid-song
                    code = worker.close(self.svc.settings["worker_exit_timeout"])
                    worker = None
                    log.error("worker process exited unexpectedly",
                              extra={"song_id": song_id, "exit_code": code})
                    hint = " It may have run out of memory." if code == -9 else ""
                    self._fail_song(song_id, f"The processing worker stopped unexpectedly "
                                             f"(exit code {code}).{hint} Try again; if it "
                                             "keeps happening, check the server log.")
                job = self._take(block=False)
        finally:
            if worker is not None:
                code = worker.close(self.svc.settings["worker_exit_timeout"])
                if code not in (0, None):
                    log.error("worker process did not exit cleanly", extra={"exit_code": code})

    def spawn_worker(self, python: str) -> WorkerProcess:  # replaced in tests
        return WorkerProcess(python)

    def _fail_song(self, song_id: str, message: str) -> None:
        """Mark the song (and the step that was running) as failed, with a safe message."""
        if self.db.song(song_id) is None:
            return  # deleted meanwhile
        steps = self.db.steps(song_id)
        step = next((s["name"] for s in steps if s["status"] == "running"), None) or \
            next((s["name"] for s in steps if s["status"] == "pending"), None)
        if step:
            self.db.set_step(song_id, step, "error", error=message)
        self.db.update_song(song_id, status="error",
                            error=f"{step}: {message}" if step else message)

    # processing ----------------------------------------------------------------------
    def _process(self, song_id: str, from_step: str) -> None:
        song = self.db.song(song_id)
        if song is None:
            return
        # Notices describe the current result; every run re-creates the ones that still apply.
        self.db.update_song(song_id, status="processing", error=None, notices=[])
        start = STEPS.index(from_step)
        ctx: dict = {"song": song, "dir": self.svc.song_dir(song_id), "from_step": from_step}
        ctx["dir"].mkdir(parents=True, exist_ok=True)
        for name in STEPS[start:]:
            step_fn = getattr(self, f"_step_{name}")
            self.db.set_step(song_id, name, "running")
            t0 = time.time()
            try:
                result = step_fn(ctx) or {}
            except Exception as exc:
                self._free_models(song_id, name)
                user_msg = str(exc) if isinstance(
                    exc, (StepError, media.MediaError, download.LinkError,
                          separate.ModelError)) else \
                    f"{name} failed ({type(exc).__name__}). See the server log for details."
                log.error("pipeline step failed",
                          extra={"song_id": song_id, "step": name, "error": str(exc),
                                 "trace": traceback.format_exc(limit=5)})
                self.db.set_step(song_id, name, "error", error=user_msg)
                self.db.update_song(song_id, status="error", error=f"{name}: {user_msg}")
                return
            status = result.pop("_status", "done")
            result["seconds"] = round(time.time() - t0, 1)
            self._free_models(song_id, name)
            self.db.set_step(song_id, name, status, detail=result)
        self.db.update_song(song_id, status="ready", error=None)

    def _free_models(self, song_id: str, step: str) -> None:
        if not self.svc.settings["free_models_after_step"]:
            return
        try:
            memory.release_models()
        except Exception as exc:
            log.error("could not free models after step",
                      extra={"song_id": song_id, "step": step, "error": str(exc)},
                      exc_info=True)
            self._add_notice(song_id, f"Could not free memory after the {step} step; the app "
                             "may use more memory until it is restarted.")

    def _add_notice(self, song_id: str, notice: str) -> None:
        song = self.db.song(song_id)
        notices = [n for n in (song["notices"] if song else []) if n != notice]
        self.db.update_song(song_id, notices=notices + [notice])

    def _save_split_estimate(self, song_id: str, current: dict, lyrics: Lyrics) -> None:
        """Without alignment, still break whole passages into display-sized lines."""
        st = self.svc.settings
        split = split_for_display(lyrics.lines, st["max_words_per_line"],
                                  st["line_balance_weight"])
        self.db.save_lyrics(song_id, Lyrics(split).to_dict(), current["source"],
                            current["model"], f"{ESTIMATED}, split into lines", None)

    def _vocals16k(self, ctx) -> np.ndarray:
        path: Path = ctx["dir"] / "vocals16k.wav"
        if "vocals16k" not in ctx:
            if not path.exists():
                raise StepError("Vocals are missing; run the separation step again")
            audio, _sr = sf.read(path, dtype="float32")
            ctx["vocals16k"] = audio
        return ctx["vocals16k"]

    # steps ---------------------------------------------------------------------------
    def _step_download(self, ctx) -> dict:
        song = ctx["song"]
        if not song.get("source_url"):
            return {"_status": "skipped", "reason": "Added from a file"}
        got = self.svc.downloader.download(song["source_url"], self.svc.downloads_dir,
                                           self.svc.settings)
        try:
            info = media.probe(got.media)
        except media.MediaError as exc:
            raise StepError(f"The downloaded file cannot be read: {exc}") from exc
        fields = {"source_path": str(got.media), "has_video": int(info.has_video),
                  "duration": info.duration, "title": got.info.title or song["title"],
                  "artist": got.info.artist or song["artist"]}
        if got.description.strip():
            self.db.save_reference(song["id"], "video", got.description, fields["title"],
                                   fields["artist"] or "", song["source_url"])
        self.db.update_song(song["id"], **fields)
        ctx["song"] = self.db.song(song["id"])
        for w in got.warnings:
            log.warning("download finished with a warning",
                        extra={"fallback": True, "song_id": song["id"], "warning": w})
            self._add_notice(song["id"], f"YouTube download warning: {w}")
        return {"file": got.media.name, "video": info.has_video,
                "subtitles": sorted(got.subtitles), "warnings": got.warnings}

    def _step_extract(self, ctx) -> dict:
        src = Path(ctx["song"]["source_path"])
        if not src.exists():
            raise StepError(f"Source file is missing: {src}")
        ctx["audio"] = media.decode(src, separate.SAMPLE_RATE, 2)
        detail = {"frames": int(len(ctx["audio"])), "sample_rate": separate.SAMPLE_RATE}
        if ctx["song"]["has_video"]:
            detail["tv_video"] = self._prepare_video(ctx["song"]["id"])
        return detail

    def _step_separate(self, ctx) -> dict:
        s = self.svc.settings
        if "audio" not in ctx:
            self._step_extract(ctx)
        opts = separate.SeparatorOptions(
            engine=s["separator_engine"], roformer_model=s["separator_roformer_model"],
            mlx_model=s["separator_mlx_model"],
            mlx_shifts=s["separator_mlx_shifts"], model=s["separator_model"],
            segment_size=s["separator_segment_size"], overlap=s["separator_overlap"])
        vocals, instrumental = separate.separate(ctx.pop("audio"), opts)
        d: Path = ctx["dir"]
        media.encode(vocals, separate.SAMPLE_RATE, d / "vocals.mp3", s["stem_bitrate"])
        media.encode(instrumental, separate.SAMPLE_RATE, d / "instrumental.mp3",
                     s["stem_bitrate"])
        mono = vocals.mean(axis=1)
        import librosa

        v16 = librosa.resample(mono, orig_sr=separate.SAMPLE_RATE, target_sr=16000)
        sf.write(d / "vocals16k.wav", v16, 16000, subtype="PCM_16")
        ctx["vocals16k"] = v16.astype(np.float32)
        return {"model": separate.model_label(opts)}

    def _language(self, ctx, text: str | None) -> tuple[language.Language, dict]:
        """The language the song is sung in, and how that is known (for the step's details).
        text: the song's lyrics, if they came with it."""
        song, s = ctx["song"], self.svc.settings
        detail: dict = {}
        if song["language_source"] in SUPPLIED:
            code, source = song["language"], song["language_source"]
        elif s["language"] != "auto":
            code, source = s["language"], "setting"
        elif text and (by_letters := language.of_text(text)):
            code, source = by_letters, "lyrics"
        else:
            found = language.detect(self._vocals16k(ctx), s["language_model"],
                                    torch_device(s["device"]), s["vad_threshold"],
                                    s["vad_min_gap"], s["asr_chunk_seconds"])
            if found is None:
                raise StepError(NO_SINGING)
            code, source = found.code, "ai"
            detail = {"language_model": found.model, "language_confidence": found.confidence,
                      "languages_heard": found.all}
            name = language.LANGUAGES[code].name
            if found.heard != code and found.heard_confidence >= s["language_min_confidence"]:
                raise StepError(f"This song seems to be in {found.heard_name}. Karaoke can write "
                                f"down {language.names()} songs so far. If it is one of these, "
                                "choose the language on the song's ✎ Lyrics page.")
            if not found.certain:
                log.warning("language not certain, using the likeliest", extra={
                    "fallback": True, "song_id": song["id"], "language": code,
                    "likeliest": found.all})
                self._add_notice(song["id"], f"The language was hard to tell, so this song was "
                                 f"taken for {name}. If that is wrong, choose the language on "
                                 "this page (✎ Lyrics).")
        self.db.update_song(song["id"], language=code, language_source=source)
        ctx["song"] = self.db.song(song["id"])
        return language.LANGUAGES[code], {"language": code, "language_source": source} | detail

    def _step_transcribe(self, ctx) -> dict:
        song = ctx["song"]
        s = self.svc.settings
        lyr_path, text = song.get("lyrics_path"), None
        if lyr_path:
            p = Path(lyr_path)
            try:
                text = p.read_text("utf-8-sig")
            except OSError as exc:
                raise StepError(f"Could not read lyrics file {p.name}") from exc
        lang, about = self._language(ctx, text)
        if text and p.parent == self.svc.downloads_dir \
                and language.of_text(text, lang.code) != lang.code:
            lyr_path = text = None  # subtitles in another language, from before 0.1.27
        if not lyr_path:  # subtitles in the language that is sung; others are translations
            p = download.subtitles_file(Path(song["source_path"]), lang.code)
            if song["source_url"] and s["youtube_use_subtitles"] and p.is_file():
                lyr_path, text = p, p.read_text("utf-8")
        if text is not None:
            lyrics = from_lrc(text) if p.suffix.lower() == ".lrc" else from_plain_text(text)
            if not lyrics.lines:
                raise StepError(f"Lyrics file {p.name} is empty")
            label = "the video's subtitles" if p.parent == self.svc.downloads_dir \
                else p.name
            self.db.save_lyrics(song["id"], lyrics.to_dict(), "file", None,
                                f"from {label}", None)
            return {"_status": "skipped", "reason": f"Using lyrics from {label}",
                    "lines": len(lyrics.lines)} | about
        device = torch_device(s["device"])
        opts = transcribe.options(s, lang, device)
        lyrics, model_id, stats = transcribe.transcribe(self._vocals16k(ctx), opts)
        if getattr(stats, "emissions", None) is not None:
            ctx["asr_emissions"] = stats.emissions
        if getattr(stats, "vowels", None) is not None:
            ctx["vowels"] = stats.vowels
            about.update(vowel_model=stats.vowel_model, vowel_marks=stats.vowel_marks)
        if getattr(stats, "singing", None) is not None:
            ctx["singing"] = stats.singing
        if not lyrics.lines:
            raise StepError(NO_SINGING)
        if stats.empty_chunks:
            where = ", ".join(f"{int(a // 60)}:{int(a % 60):02d}" for a, _ in stats.empty_chunks)
            log.warning("some sung passages produced no text",
                        extra={"fallback": True, "song_id": song["id"],
                               "passages": stats.empty_chunks})
            self._add_notice(song["id"], f"No words were heard in {len(stats.empty_chunks)} sung "
                             f"passage(s) (at {where}). If there are any, add them in the lyrics "
                             "editor.")
        if stats.unsupported_options:
            self._add_notice(song["id"], f"{opts.model_hf} does not support "
                             f"{' or '.join(stats.unsupported_options)}, so it was used "
                             "without; it may write words during music or in the wrong "
                             "language.")
        if stats.implausible_chunks:
            where = ", ".join(f"{int(a // 60)}:{int(a % 60):02d}"
                              for a, _ in stats.implausible_chunks)
            log.warning("removed made-up text from transcription",
                        extra={"fallback": True, "song_id": song["id"],
                               "passages": stats.implausible_chunks})
            self._add_notice(song["id"], f"Removed text that could not have been sung at "
                             f"{where} (the speech model made it up from near-silence). If "
                             "there are lyrics there, add them in the lyrics editor.")
        note = ESTIMATED if stats.estimated_timing else None
        version = self.db.save_lyrics(song["id"], lyrics.to_dict(), "whisper", model_id,
                                      note, None)
        return {"model": model_id, "lines": len(lyrics.lines), "version": version,
                "passages": stats.chunks, "retried_passages": stats.retried_chunks,
                "loop_retries": stats.loop_retries,
                "empty_passages": stats.empty_chunks,
                "made_up_passages": stats.implausible_chunks} | about

    def _step_correct(self, ctx) -> dict:
        """Fix misheard words with the song's real lyrics. Never fails the song: without
        matching lyrics the words stay as heard, and the user is told."""
        song, s = ctx["song"], self.svc.settings
        song_id = song["id"]
        current = self.db.lyrics(song_id)
        if current is None:
            raise StepError("No words to check")
        if ctx["from_step"] == "correct":  # asked for: also for lyrics that were typed or timed
            base = self.svc.before_check(song_id) or current
        elif not s["words_check"]:
            return {"_status": "skipped", "reason": "The word check is turned off in Settings"}
        elif current["source"] != "whisper":
            return {"_status": "skipped", "reason": "These lyrics were not written by the AI"}
        else:
            base = current
        heard = Lyrics.from_dict(base["data"])
        if "vowels" in ctx:
            # Use the original spelling when looking up or matching a lyric sheet.
            from .persian_vowels import unmark

            heard = unmark(heard)
        opts = lookup.LookupOptions(
            min_match=s["words_check_min_match"], good_match=s["words_check_good_match"],
            max_searches=s["words_check_searches"],
            youtube_results=s["words_check_youtube_results"],
            youtube_length=s["words_check_youtube_length"], timeout=s["words_check_timeout"],
            match=correct.MatchOptions(min_line_score=s["words_check_min_line"],
                                       max_added_words=s["words_check_added_words"],
                                       max_extra_letters=s["words_check_extra_letters"],
                                       arabic=song["language"] == "ar"),
            sites=sites_for(s["words_check_sites"], song["language"]),
            max_pages=s["words_check_pages"],
            pages_per_search=s["words_check_pages_per_search"],
            min_alike=s["words_check_alike"],
            heard_lines=s["words_check_heard_lines"], heard_words=s["words_check_heard_words"],
            pause=s["words_check_pause"])
        refs = {r["provider"]: r for r in self.db.references(song_id)}
        supplied = next((refs[p] for p in SUPPLIED if p in refs), None)
        if supplied is not None:
            found, search = self._compare_supplied(heard, supplied, opts)
        else:
            found, search = lookup.find(
                heard, lookup.Song(song["title"], song["artist"], song["duration"],
                                   refs.get("video", {}).get("text", "")), opts,
                lambda words, n: self.svc.downloader.search(words, n, s), self.lyrics_site(opts),
                self.websites(opts))
        detail = {"searches": search.queries, "sites": search.sites, "compared": search.compared,
                  "problems": search.problems, "checked_version": base["version"]}
        if found is None:
            return detail | self._words_not_checked(ctx, search, supplied is not None)
        ref, score = found.reference, found.match.score
        fixed = correct.fix(heard, found.match, opts.match)
        singing = ctx.pop("singing", None)
        if (singing is not None and supplied is None and base["source"] == "whisper"
                and opts.match == correct.MatchOptions()):
            from .persian_singing import reconcile

            fixed = reconcile(heard, ref.lyrics(), singing, fixed, opts.min_match)
        if "vowels" in ctx:
            from .persian_vowels import apply

            fixed.lyrics = apply(fixed.lyrics, ctx["vowels"], s["asr_vowel_confidence"])
        where = site_of(ref.url) if ref.provider == "web" else REFERENCE_LABEL[ref.provider]
        note = f"{len(fixed.changes)} places fixed with lyrics from {where}"
        if (base["note"] or "").startswith(ESTIMATED):
            note = f"{ESTIMATED}; {note}"
        try:
            version = self.db.save_lyrics(song_id, fixed.lyrics.to_dict(), "reference",
                                          ref.model or where, note, current["version"])
        except VersionConflict:
            log.warning("lyrics edited while their words were checked; keeping the edit",
                        extra={"fallback": True, "song_id": song_id})
            self._add_notice(song_id, "The lyrics were edited while their words were being "
                             "checked, so the edit was kept and the check was not used.")
            return detail | {"_status": "skipped", "fallback": True,
                             "reason": "The lyrics were edited meanwhile"}
        if supplied is None and ref.provider != "video":
            self.db.save_reference(song_id, ref.provider, ref.text, ref.title, ref.artist,
                                   ref.url)
        self.db.use_reference(song_id, ref.provider, score)
        log.info("misheard words fixed", extra={
            "song_id": song_id, "provider": ref.provider, "match": round(score, 2),
            "changes": len(fixed.changes)})
        return detail | {"provider": ref.provider, "from": where, "title": ref.title,
                         "artist": ref.artist, "url": ref.url, "match": round(score, 2),
                         "version": version, "words_not_in_lyrics": fixed.unmatched_words,
                         "changes": [{"at": c.at, "heard": c.heard, "fixed": c.fixed}
                                     for c in fixed.changes]}

    def lyrics_site(self, opts: lookup.LookupOptions) -> lookup.Lrclib:  # replaced in tests
        return lookup.Lrclib(opts.timeout)

    def websites(self, opts: lookup.LookupOptions) -> Web:  # replaced in tests
        return Web(opts.timeout, opts.pause)

    @staticmethod
    def _compare_supplied(heard: Lyrics, row: dict, opts: lookup.LookupOptions
                          ) -> tuple[lookup.Found | None, lookup.Search]:
        ref = lookup.Reference(row["text"], row["provider"], model=row["model"])
        m = correct.match(heard, ref.lyrics(), opts.match)
        ok = m.score >= opts.min_match
        return (lookup.Found(ref, m) if ok else None,
                lookup.Search(compared=1, best_score=m.score))

    def _words_not_checked(self, ctx, search: lookup.Search, supplied: bool) -> dict:
        song_id = ctx["song"]["id"]
        ctx["words_unchanged"] = True
        if supplied:
            why = (f"the lyrics you gave match only {search.best_score:.0%} of what is sung. "
                   "Are they for this song?")
            hint = ""
        elif search.problems:
            why, hint = f"{'; '.join(search.problems)}.", " Try again from the lyrics page."
        else:
            why = "no matching lyrics were found online."
            hint = " If you have them, paste them on the lyrics page."
        log.warning("words not checked; keeping them as they were",
                    extra={"fallback": True, "song_id": song_id, "searches": search.queries,
                           "best_match": round(search.best_score, 2),
                           "problems": search.problems})
        self._add_notice(song_id, f"Words not checked: {why}{hint}")
        return {"_status": "skipped", "fallback": True, "reason": f"Words not checked: {why}",
                "best_match": round(search.best_score, 2)}

    def _step_align(self, ctx) -> dict:
        song_id = ctx["song"]["id"]
        s = self.svc.settings
        current = self.db.lyrics(song_id)
        if current is None:
            raise StepError("No lyrics to align")
        lyrics = Lyrics.from_dict(current["data"])
        if ctx.get("words_unchanged") and current["source"] == "aligner":
            return {"_status": "skipped", "reason": "The words did not change"}
        fixed = current["source"] == "reference"
        estimated = (current.get("note") or "").startswith(ESTIMATED)
        rough = "estimated" if estimated else "earlier" if fixed else current["source"]
        if not s["align_enabled"]:
            if not lyrics.timed:
                raise StepError("These lyrics have no timing. Turn on forced alignment in "
                                "Settings, or paste timed (.lrc) lyrics.")
            if estimated:
                log.warning("alignment off; showing estimated word timing",
                            extra={"fallback": True, "song_id": song_id})
                self._add_notice(song_id, "Word timing is estimated because alignment is "
                                 "turned off in Settings.")
                self._save_split_estimate(song_id, current, lyrics)
            return {"_status": "skipped", "reason": "Alignment is turned off in Settings"}
        try:
            device = torch_device(s["device"])
            # By its letters: someone may have typed the lyrics because the language was wrong.
            lang = language.LANGUAGES[language.of_lyrics(lyrics, ctx["song"]["language"])]
            model_id = language.timing_model(s[lang.align_model])
            em = ctx.pop("asr_emissions", None)
            singing = em is not None
            if em is None or em.model_id != model_id or s["align_chunk_seconds"] != 30:
                em = align_mod.compute_emissions(
                    self._vocals16k(ctx), model_id, device, s["align_chunk_seconds"])
            dropped: list = []
            heard_by_ai = current["source"] == "whisper" or (
                fixed and self.svc.words_from(song_id) == "whisper")
            if heard_by_ai and em.transcribes and s["align_min_heard"] > 0:
                # Only machine transcriptions: never remove lines a person or a file provided.
                lyrics, dropped = align_mod.drop_unheard(em, lyrics, s["align_min_heard"])
                if not lyrics.lines:
                    raise StepError("None of the transcribed lines could be heard in the "
                                    "vocals. Add the lyrics in the lyrics editor.")
            aligned, stats = align_mod.align(
                em, lyrics, s["align_min_score"],
                # Checking the words can move some to the next passage (correct._rejoin).
                align_mod.PASSAGE_PAD_S if estimated and not fixed else align_mod.WINDOW_PAD_S)
            if singing and heard_by_ai:
                from .persian_singing import recover_timing

                aligned, stats = recover_timing(em, aligned, stats)
        except Exception as exc:
            if isinstance(exc, StepError) or not lyrics.timed:
                raise
            # Fallback: keep the existing (Whisper/.lrc) timing, and say so.
            log.warning("alignment failed; keeping previous timing",
                        extra={"fallback": True, "song_id": song_id, "error": str(exc)},
                        exc_info=True)
            self._add_notice(song_id, "Word timing could not be refined by the aligner; "
                             f"showing the {rough} timing instead.")
            if estimated or fixed:
                self._save_split_estimate(song_id, current, lyrics)
            return {"_status": "skipped", "fallback": True,
                    "reason": f"Alignment failed ({type(exc).__name__}); kept {rough} timing"}
        if dropped:
            where = ", ".join(f"{int(t // 60)}:{int(t % 60):02d}" for t, _, _ in dropped)
            log.warning("removed transcribed lines the aligner could not hear",
                        extra={"fallback": True, "song_id": song_id,
                               "lines": [(t, r) for t, _, r in dropped]})
            self._add_notice(song_id, f"Removed {len(dropped)} transcribed line(s) at {where} "
                             "that could not be heard in the vocals (likely made up by the "
                             "speech model during music). If lyrics are missing there, add "
                             "them in the lyrics editor.")
        if stats.kept_lines:
            log.warning("some lines kept rough timing",
                        extra={"fallback": True, "song_id": song_id,
                               "lines": stats.kept_lines})
            self._add_notice(song_id, f"{len(stats.kept_lines)} of {len(lyrics.lines)} passages "
                             f"use {rough} timing (aligner was not confident).")
        aligned = Lyrics(split_for_display(aligned.lines, s["max_words_per_line"],
                                           s["line_balance_weight"]))
        # After the split, which goes by the pauses that the model hears between words.
        align_mod.follow_voice(aligned.lines, self._vocals16k(ctx), s["align_voice_level"])
        if heard_by_ai and "vowels" in ctx:
            from .persian_vowels import apply

            aligned = apply(aligned, ctx["vowels"], s["asr_vowel_confidence"])
        version = self.db.save_lyrics(
            song_id, aligned.to_dict(), "aligner", em.model_id,
            f"aligned from v{current['version']} "
            f"({f'words checked with {current["model"]}' if fixed else current['source']})", None)
        return {"model": em.model_id, "version": version, "aligned_lines": stats.aligned_lines,
                "kept_lines": stats.kept_lines,
                "dropped_unheard": [{"at": t, "heard": r} for t, _, r in dropped],
                "mean_score": None if stats.mean_score is None else round(stats.mean_score, 2)}
