"""Worker process that runs the processing steps, so the server never loads the AI libraries.

The server starts `python -m karaoke.worker` when a song needs processing and keeps it while
more songs are queued. When the queue is empty it closes the worker's stdin and the process
exits, handing all of its memory (PyTorch, MLX, transformers, models) back to the system.

Protocol, one JSON object per line:
  server -> worker (stdin):  {"song_id": "...", "from_step": "separate"}
  worker -> server (result pipe): {"song_id": "...", "status": "ready" | "error" | ...}

The result pipe is the worker's original stdout. Python's sys.stdout is pointed at stderr,
so anything a library prints lands in the server log instead of corrupting the protocol.
Step progress, results and errors are written to the shared database as usual.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
from typing import IO

log = logging.getLogger(__name__)


def serve(jobs: IO[str], results: IO[str]) -> None:
    from .config import Settings
    from .pipeline import Pipeline
    from .service import Service

    for line in jobs:
        if not line.strip():
            continue
        job = json.loads(line)
        song_id = job["song_id"]
        # Fresh settings and service per song, so changes made on the Settings page while
        # the worker is alive apply to the next song.
        svc = Service(Settings())
        Pipeline(svc)._process(song_id, job["from_step"])
        song = svc.db.song(song_id)
        results.write(json.dumps({"song_id": song_id,
                                  "status": song["status"] if song else "deleted"}) + "\n")
        results.flush()


def _lifeline_fd() -> int | None:
    """The read end of the server's lifeline pipe (an inherited handle on Windows)."""
    if (fd := os.environ.get("KARAOKE_LIFELINE_FD")) is not None:
        return int(fd)
    if (handle := os.environ.get("KARAOKE_LIFELINE_HANDLE")) is not None and os.name == "nt":
        import msvcrt

        return msvcrt.open_osfhandle(int(handle), os.O_RDONLY)
    return None


def _watch_lifeline() -> None:
    """Exit at once if the server process goes away, so no orphan keeps processing."""
    fd = _lifeline_fd()
    if fd is None:
        return

    def watch() -> None:
        try:
            os.read(fd, 1)  # blocks; returns b"" when the server's end closes
        except OSError as exc:  # Windows reports the closed pipe as an error instead
            log.info("lifeline closed", extra={"error": str(exc)})
        log.error("server process went away; stopping worker", extra={"pid": os.getpid()})
        os._exit(1)

    threading.Thread(target=watch, name="lifeline", daemon=True).start()


def main() -> None:
    from .cli import setup_logging

    results = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8")
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())  # C-level prints go to the log too
    sys.stdout = sys.stderr
    setup_logging()
    _watch_lifeline()
    log.info("worker started", extra={"pid": os.getpid()})
    try:
        serve(sys.stdin, results)
    except Exception:
        log.error("worker crashed", exc_info=True)
        sys.exit(1)
    log.info("worker finished; exiting to free memory", extra={"pid": os.getpid()})


if __name__ == "__main__":
    main()
