"""The AI components (PyTorch, transformers, separation and alignment code), on demand.

The app itself is small: the web server, the library and YouTube links. The AI steps run in a
separate worker process (worker.py), and the libraries that process needs are installed the
first time a song needs them, picked for this computer:

- Mac with Apple Silicon: PyTorch with the Apple GPU, plus MLX (Demucs, Whisper).
- PC with an NVIDIA GPU (Windows): the CUDA build of PyTorch.
- Anything else: the CPU build of PyTorch.

They go into their own environment, <data dir>/runtime/ai-<variant>, installed by uv from the
app's uv.lock (the exact versions the app was tested with). Progress and errors are kept in
`Runtime.status` (also written to runtime/status.json) for the Songs page, the TV and agents.
When the app's own environment already has the AI libraries (a developer setup with
`uv sync --extra ai`), the worker simply uses that.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

from .config import data_dir
from .device import is_apple_silicon

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent  # the app folder: pyproject.toml + uv.lock
AI_MODULES = ("torch", "transformers", "audio_separator")
CUDA_BUILD = (13, 2)  # pyproject's "cuda" extra is PyTorch for CUDA 13.2 (cu132)
VARIANT_LABEL = {"apple": "Apple GPU", "cuda": "NVIDIA GPU (CUDA)", "cpu": "CPU"}

_DOWNLOADING = re.compile(r"^Downloading (\S+) \(([\d.]+)\s*(B|KiB|MiB|GiB)\)")
_DOWNLOADED = re.compile(r"^\s*Downloaded (\S+)")
_UNIT = {"B": 1, "KiB": 1024, "MiB": 1024 ** 2, "GiB": 1024 ** 3}


class RuntimeSetupError(Exception):
    """The AI components could not be installed; the message is safe to show to the user."""


@dataclass
class Status:
    state: str = "missing"  # missing | installing | ready | builtin | error
    variant: str = ""  # apple | cuda | cpu
    message: str = ""  # what to tell the user
    notice: str = ""  # a fallback the user should know about (e.g. GPU driver too old)
    done_bytes: int = 0
    total_bytes: int = 0
    current: str = ""  # the package being downloaded
    updated_at: float = 0.0


@dataclass
class Progress:
    """Download progress parsed from uv's output (sizes of the larger packages)."""

    sizes: dict[str, int]
    done: set[str]

    def feed(self, line: str) -> bool:
        """Take one line of uv output; True if it changed the progress."""
        if m := _DOWNLOADING.match(line):
            self.sizes[m[1]] = int(float(m[2]) * _UNIT[m[3]])
            return True
        if (m := _DOWNLOADED.match(line)) and m[1] in self.sizes:
            self.done.add(m[1])
            return True
        return False

    @property
    def total(self) -> int:
        return sum(self.sizes.values())

    @property
    def finished(self) -> int:
        return sum(self.sizes[n] for n in self.done)

    @property
    def current(self) -> str:
        pending = [n for n in self.sizes if n not in self.done]
        return max(pending, key=self.sizes.get) if pending else ""


def nvidia_cuda_version(run: Callable[..., subprocess.CompletedProcess] = subprocess.run
                        ) -> tuple[int, int] | None:
    """Highest CUDA version the NVIDIA driver supports, or None without an NVIDIA GPU."""
    exe = shutil.which("nvidia-smi")
    if exe is None:
        return None
    try:
        out = run([exe], capture_output=True, text=True, encoding="utf-8", errors="replace",
                  timeout=15)
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("nvidia-smi failed; treating this computer as having no NVIDIA GPU",
                    extra={"fallback": True, "error": str(exc)})
        return None
    m = re.search(r"CUDA Version:\s*(\d+)\.(\d+)", out.stdout or "")
    return (int(m[1]), int(m[2])) if out.returncode == 0 and m else None


class Runtime:
    def __init__(self, settings, root: Path = ROOT):
        self.settings = settings
        self.root = root
        self._lock = threading.Lock()  # one install at a time
        self._status_lock = threading.Lock()
        self._status = self._initial_status()

    # status ----------------------------------------------------------------------------
    @property
    def status(self) -> dict:
        with self._status_lock:
            return asdict(self._status)

    def _set(self, **fields) -> None:
        with self._status_lock:
            for k, v in fields.items():
                setattr(self._status, k, v)
            self._status.updated_at = time.time()
            snapshot = asdict(self._status)
        path = data_dir() / "runtime" / "status.json"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(snapshot, indent=2), "utf-8")
            tmp.replace(path)
        except OSError as exc:  # status stays correct in memory; the file is for agents
            log.error("could not save AI components status", extra={"error": str(exc)})

    def _initial_status(self) -> Status:
        if self.builtin():
            return Status("builtin", message="Using the AI libraries installed with the app.")
        variant, notice = self.variant()
        if self.python_for(variant).exists():
            return Status("ready", variant, f"Installed for the {VARIANT_LABEL[variant]}.",
                          notice)
        return Status("missing", variant, "Downloaded the first time a song is processed.",
                      notice)

    # choices ---------------------------------------------------------------------------
    @staticmethod
    def builtin() -> bool:
        """True when this Python already has the AI libraries (developer setup)."""
        return all(importlib.util.find_spec(m) is not None for m in AI_MODULES)

    def variant(self) -> tuple[str, str]:
        """(variant, notice): which build to install here, and any fallback to mention."""
        choice = self.settings["ai_hardware"]
        if is_apple_silicon():
            return "apple", ""
        if choice == "cpu":
            return "cpu", ""
        cuda = nvidia_cuda_version() if sys.platform == "win32" else None
        if cuda is None:
            if choice == "cuda":
                notice = ("NVIDIA GPU (CUDA) is selected in Settings, but no NVIDIA GPU was "
                          "found" + ("" if sys.platform == "win32" else
                                     " (the GPU build is offered on Windows)")
                          + ". Using the CPU, which is much slower.")
                log.warning("CUDA selected but not available; using CPU",
                            extra={"fallback": True, "platform": sys.platform})
                return "cpu", notice
            return "cpu", ""
        if cuda < CUDA_BUILD:
            log.warning("NVIDIA driver too old for the CUDA build; using CPU",
                        extra={"fallback": True, "driver_cuda": cuda})
            return "cpu", (f"Your NVIDIA driver supports CUDA {cuda[0]}.{cuda[1]}, but the GPU "
                           f"build needs CUDA {CUDA_BUILD[0]}.{CUDA_BUILD[1]}. Using the CPU, "
                           "which is much slower. Update the NVIDIA driver to use the GPU.")
        return "cuda", ""

    def env_dir(self, variant: str) -> Path:
        return data_dir() / "runtime" / f"ai-{variant}"

    def python_for(self, variant: str) -> Path:
        env = self.env_dir(variant)
        return env / "Scripts" / "python.exe" if os.name == "nt" else env / "bin" / "python"

    # install ---------------------------------------------------------------------------
    def ensure(self) -> str:
        """Python to run the worker with, installing or updating the AI components first.

        Raises RuntimeSetupError (shown to the user) when they cannot be installed.
        """
        if self.builtin():
            return sys.executable
        with self._lock:
            variant, notice = self.variant()
            python = self.python_for(variant)
            if not python.exists() and not self.settings["ai_auto_install"]:
                msg = ("The AI components are not downloaded yet. Open Settings → AI "
                       "components and press Download, or turn on automatic download.")
                self._set(state="missing", variant=variant, notice=notice, message=msg)
                raise RuntimeSetupError(msg)
            if not python.exists():  # first time: minutes; show it everywhere at once
                self._set(state="installing", variant=variant, notice=notice, done_bytes=0,
                          total_bytes=0, current="",
                          message=f"Downloading the AI components for the "
                                  f"{VARIANT_LABEL[variant]} (one time)…")
            else:  # a quick check; becomes "installing" only if the app's update needs files
                self._set(variant=variant, notice=notice)
            try:
                self._sync(variant)
            except RuntimeSetupError as exc:
                self._set(state="error", message=str(exc), current="")
                raise
            if not python.exists():
                msg = "The AI components were installed but their Python is missing."
                log.error(msg, extra={"python": str(python)})
                self._set(state="error", message=msg + " Press Retry.", current="")
                raise RuntimeSetupError(msg)
            self._set(state="ready", current="",
                      message=f"Installed for the {VARIANT_LABEL[variant]}.")
            return str(python)

    def _uv(self) -> list[str]:
        """Command that runs uv (the starter puts it on PATH; `uv run` sets $UV)."""
        uv = os.environ.get("UV") or shutil.which("uv")
        if not uv:
            log.error("uv not found; cannot install the AI components")
            raise RuntimeSetupError("Can't download the AI components: the uv tool was not "
                                    "found. Start the app with the Karaoke starter "
                                    "(Karaoke.cmd / Karaoke.command / karaoke.sh).")
        return [uv]

    def command(self, variant: str) -> list[str]:
        extras = ["--extra", "ai"] + (["--extra", "cuda"] if variant == "cuda" else [])
        return [*self._uv(), "sync", "--project", str(self.root), "--frozen", "--no-dev",
                "--color", "never", "--python", sys.executable, *extras]

    def _sync(self, variant: str) -> None:
        if not (self.root / "uv.lock").is_file():
            log.error("uv.lock missing; cannot install the AI components",
                      extra={"root": str(self.root)})
            raise RuntimeSetupError("Can't download the AI components: this copy of the app "
                                    "is incomplete (uv.lock is missing). Download it again.")
        cmd = self.command(variant)
        env = os.environ | {"UV_PROJECT_ENVIRONMENT": str(self.env_dir(variant))}
        log.info("installing AI components", extra={"variant": variant})
        progress, tail, last = Progress({}, set()), [], 0.0
        try:
            proc = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                    errors="replace")
        except OSError as exc:
            log.error("could not run uv", extra={"error": str(exc)})
            raise RuntimeSetupError("Can't download the AI components: the uv tool could "
                                    "not be started. See the server log.") from exc
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.rstrip()
            tail = (tail + [line])[-20:]
            if progress.feed(line) and time.time() - last > 0.5:
                last = time.time()
                extra = {} if self.status["state"] == "installing" else {
                    "state": "installing", "message": "Updating the AI components…"}
                self._set(done_bytes=progress.finished, total_bytes=progress.total,
                          current=progress.current, **extra)
        code = proc.wait()
        self._set(done_bytes=progress.finished, total_bytes=progress.total)
        if code != 0:
            log.error("installing AI components failed",
                      extra={"variant": variant, "exit_code": code, "uv_output": "\n".join(tail)})
            raise RuntimeSetupError("Couldn't download the AI components. Check the internet "
                                    "connection and free disk space, then press Retry. "
                                    "Details are in the server log.")
        log.info("AI components ready", extra={"variant": variant,
                                                "downloaded_bytes": progress.finished})
