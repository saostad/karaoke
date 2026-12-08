"""Background worker that runs the processing steps for one song at a time.

Steps: extract -> separate -> transcribe -> align. Every step's status, timing, error and
details are stored in the database so the UI (or an agent) can see exactly where a song is.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
import traceback
from pathlib import Path

import numpy as np
import soundfile as sf

from . import align as align_mod
from . import download, media, separate, transcribe
from .db import STEP_NAMES
from .device import torch_device
from .lyrics import Lyrics, from_lrc, from_plain_text, resplit_at_pauses
from .service import Service

log = logging.getLogger(__name__)
STEPS = STEP_NAMES
ESTIMATED = "estimated timing"  # lyrics note: word times spread evenly, alignment pending


class StepError(Exception):
    """Failure with a message that is safe to show to the user."""


class Pipeline:
    def __init__(self, service: Service):
        self.svc = service
        self.db = service.db
        self.q: queue.Queue[tuple[str, str]] = queue.Queue()
        self._pending: dict[str, str] = {}
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        service.attach_pipeline(self)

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

    def _run(self) -> None:
        while True:
            song_id, _ = self.q.get()
            with self._lock:
                from_step = self._pending.pop(song_id, None)
            if from_step is None:
                continue
            try:
                self._process(song_id, from_step)
            except Exception:  # last-resort guard so the worker never dies
                log.error("pipeline crashed", extra={"song_id": song_id}, exc_info=True)

    # processing ----------------------------------------------------------------------
    def _process(self, song_id: str, from_step: str) -> None:
        song = self.db.song(song_id)
        if song is None:
            return
        # Notices describe the current result; every run re-creates the ones that still apply.
        self.db.update_song(song_id, status="processing", error=None, notices=[])
        start = STEPS.index(from_step)
        ctx: dict = {"song": song, "dir": self.svc.song_dir(song_id)}
        ctx["dir"].mkdir(parents=True, exist_ok=True)
        for name in STEPS[start:]:
            step_fn = getattr(self, f"_step_{name}")
            self.db.set_step(song_id, name, "running")
            t0 = time.time()
            try:
                result = step_fn(ctx) or {}
            except Exception as exc:
                user_msg = str(exc) if isinstance(
                    exc, (StepError, media.MediaError, download.LinkError)) else \
                    f"{name} failed ({type(exc).__name__}). See the server log for details."
                log.error("pipeline step failed",
                          extra={"song_id": song_id, "step": name, "error": str(exc),
                                 "trace": traceback.format_exc(limit=5)})
                self.db.set_step(song_id, name, "error", error=user_msg)
                self.db.update_song(song_id, status="error", error=f"{name}: {user_msg}")
                return
            status = result.pop("_status", "done")
            result["seconds"] = round(time.time() - t0, 1)
            self.db.set_step(song_id, name, status, detail=result)
        self.db.update_song(song_id, status="ready", error=None)

    def _add_notice(self, song_id: str, notice: str) -> None:
        song = self.db.song(song_id)
        notices = [n for n in (song["notices"] if song else []) if n != notice]
        self.db.update_song(song_id, notices=notices + [notice])

    def _save_split_estimate(self, song_id: str, current: dict, lyrics: Lyrics) -> None:
        """Without alignment, still break whole passages into display-sized lines."""
        st = self.svc.settings
        split = resplit_at_pauses(lyrics.lines, st["max_words_per_line"],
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
        if got.subtitles:
            fields["lyrics_path"] = str(got.subtitles)
        self.db.update_song(song["id"], **fields)
        ctx["song"] = self.db.song(song["id"])
        for w in got.warnings:
            log.warning("download finished with a warning",
                        extra={"fallback": True, "song_id": song["id"], "warning": w})
            self._add_notice(song["id"], f"YouTube download warning: {w}")
        detail = {"file": got.media.name, "video": info.has_video,
                  "subtitles": got.subtitle_lang, "warnings": got.warnings}
        if got.subtitles:
            detail["reason"] = f"Lyrics from the video's {got.subtitle_lang} subtitles"
        return detail

    def _step_extract(self, ctx) -> dict:
        src = Path(ctx["song"]["source_path"])
        if not src.exists():
            raise StepError(f"Source file is missing: {src}")
        ctx["audio"] = media.decode(src, separate.SAMPLE_RATE, 2)
        return {"frames": int(len(ctx["audio"])), "sample_rate": separate.SAMPLE_RATE}

    def _step_separate(self, ctx) -> dict:
        s = self.svc.settings
        if "audio" not in ctx:
            self._step_extract(ctx)
        vocals, instrumental = separate.separate(ctx.pop("audio"), s["separator_model"],
                                                 s["separator_segment_size"])
        d: Path = ctx["dir"]
        media.encode(vocals, separate.SAMPLE_RATE, d / "vocals.mp3", s["stem_bitrate"])
        media.encode(instrumental, separate.SAMPLE_RATE, d / "instrumental.mp3",
                     s["stem_bitrate"])
        mono = vocals.mean(axis=1)
        import librosa

        v16 = librosa.resample(mono, orig_sr=separate.SAMPLE_RATE, target_sr=16000)
        sf.write(d / "vocals16k.wav", v16, 16000, subtype="PCM_16")
        ctx["vocals16k"] = v16.astype(np.float32)
        return {"model": s["separator_model"]}

    def _step_transcribe(self, ctx) -> dict:
        song = ctx["song"]
        s = self.svc.settings
        lyr_path = song.get("lyrics_path")
        if lyr_path:
            p = Path(lyr_path)
            try:
                text = p.read_text("utf-8-sig")
            except OSError as exc:
                raise StepError(f"Could not read lyrics file {p.name}") from exc
            lyrics = from_lrc(text) if p.suffix.lower() == ".lrc" else from_plain_text(text)
            if not lyrics.lines:
                raise StepError(f"Lyrics file {p.name} is empty")
            label = "the video's subtitles" if p.parent == self.svc.downloads_dir \
                else p.name
            self.db.save_lyrics(song["id"], lyrics.to_dict(), "file", None,
                                f"from {label}", None)
            return {"_status": "skipped", "reason": f"Using lyrics from {label}",
                    "lines": len(lyrics.lines)}
        opts = transcribe.AsrOptions(
            backend=s["asr_backend"], model_hf=s["asr_model_hf"], model_mlx=s["asr_model_mlx"],
            model_faster=s["asr_model_faster"], compute_type=s["asr_compute_type"],
            language=s["asr_language"], beam_size=s["asr_beam_size"],
            condition_on_previous=s["asr_condition_on_previous"],
            initial_prompt=s["asr_initial_prompt"],
            suppress_words=s["asr_suppress_words"],
            max_words_per_line=s["max_words_per_line"],
            vad_threshold=s["vad_threshold"], vad_min_gap=s["vad_min_gap"],
            chunk_seconds=s["asr_chunk_seconds"],
            repetition_penalty=s["asr_repetition_penalty"],
            no_repeat_ngram=s["asr_no_repeat_ngram"],
            loop_compression_ratio=s["asr_loop_compression_ratio"],
            loop_repetition_penalty=s["asr_loop_repetition_penalty"],
            loop_no_repeat_ngram=s["asr_loop_no_repeat_ngram"],
            loop_temperature=s["asr_loop_temperature"],
            device=torch_device(s["device"]),
        )
        lyrics, model_id, stats = transcribe.transcribe(self._vocals16k(ctx), opts)
        if not lyrics.lines:
            raise StepError("No singing was recognized. Check the audio, or add the lyrics "
                            "as text in the editor.")
        if stats.empty_chunks:
            where = ", ".join(f"{int(a // 60)}:{int(a % 60):02d}" for a, _ in stats.empty_chunks)
            log.warning("some sung passages produced no text",
                        extra={"fallback": True, "song_id": song["id"],
                               "passages": stats.empty_chunks})
            self._add_notice(song["id"], f"{len(stats.empty_chunks)} sung passage(s) could not "
                             f"be transcribed (at {where}). Add those lines in the lyrics editor.")
        note = ESTIMATED if stats.estimated_timing else None
        version = self.db.save_lyrics(song["id"], lyrics.to_dict(), "whisper", model_id,
                                      note, None)
        return {"model": model_id, "lines": len(lyrics.lines), "version": version,
                "passages": stats.chunks, "retried_passages": stats.retried_chunks,
                "loop_retries": stats.loop_retries,
                "empty_passages": stats.empty_chunks}

    def _step_align(self, ctx) -> dict:
        song_id = ctx["song"]["id"]
        s = self.svc.settings
        current = self.db.lyrics(song_id)
        if current is None:
            raise StepError("No lyrics to align")
        lyrics = Lyrics.from_dict(current["data"])
        estimated = current.get("note") == ESTIMATED
        rough = "estimated" if estimated else current["source"]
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
            em = align_mod.compute_emissions(self._vocals16k(ctx), s["align_model"], device,
                                             s["align_chunk_seconds"])
            aligned, stats = align_mod.align(em, lyrics, s["align_min_score"])
        except Exception as exc:
            if not lyrics.timed:
                raise
            # Fallback: keep the existing (Whisper/.lrc) timing, and say so.
            log.warning("alignment failed; keeping previous timing",
                        extra={"fallback": True, "song_id": song_id, "error": str(exc)},
                        exc_info=True)
            self._add_notice(song_id, "Word timing could not be refined by the aligner; "
                             f"showing the {rough} timing instead.")
            if estimated:
                self._save_split_estimate(song_id, current, lyrics)
            return {"_status": "skipped", "fallback": True,
                    "reason": f"Alignment failed ({type(exc).__name__}); kept {rough} timing"}
        if stats.kept_lines:
            log.warning("some lines kept rough timing",
                        extra={"fallback": True, "song_id": song_id,
                               "lines": stats.kept_lines})
            self._add_notice(song_id, f"{len(stats.kept_lines)} of {len(lyrics.lines)} passages "
                             f"use {rough} timing (aligner was not confident).")
        aligned = Lyrics(resplit_at_pauses(aligned.lines, s["max_words_per_line"],
                                           s["line_balance_weight"]))
        version = self.db.save_lyrics(
            song_id, aligned.to_dict(), "aligner", em.model_id,
            f"aligned from v{current['version']} ({current['source']})", None)
        return {"model": em.model_id, "version": version, "aligned_lines": stats.aligned_lines,
                "kept_lines": stats.kept_lines,
                "mean_score": None if stats.mean_score is None else round(stats.mean_score, 2)}
