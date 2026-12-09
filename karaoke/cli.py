"""Command line: `karaoke serve`, `karaoke add <files, folders or links>`."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path


class _ExtraFormatter(logging.Formatter):
    """Append structured `extra=` fields (song_id, fallback, error...) to log lines."""

    _std = set(vars(logging.LogRecord("", 0, "", 0, "", None, None))) | {"message", "asctime"}

    def format(self, record: logging.LogRecord) -> str:
        base = super().format(record)
        extras = {k: v for k, v in vars(record).items() if k not in self._std and k != "trace"}
        if extras:
            base += " " + " ".join(f"{k}={v!r}" for k, v in extras.items())
        if getattr(record, "trace", None):
            base += "\n" + record.trace
        return base


def setup_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(_ExtraFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s",
                                         "%H:%M:%S"))
    logging.basicConfig(level=level, handlers=[handler], force=True)


def _open_when_up(port: int, wait_seconds: float = 60.0) -> None:
    """Open http://localhost:<port> in the browser as soon as the server accepts connections."""
    import socket
    import threading
    import time
    import webbrowser

    def wait_and_open() -> None:
        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=1):
                    break
            except OSError:
                time.sleep(0.3)
        else:
            logging.getLogger(__name__).error(
                "server did not start in time; not opening the browser",
                extra={"port": port, "waited_s": wait_seconds})
            return
        url = f"http://localhost:{port}/"
        if not webbrowser.open(url):
            logging.getLogger(__name__).warning(
                "could not open a web browser; open the address yourself",
                extra={"url": url, "fallback": True})

    threading.Thread(target=wait_and_open, name="open-browser", daemon=True).start()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="karaoke", description="Persian karaoke maker")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_serve = sub.add_parser("serve", help="Start the web app")
    p_serve.add_argument("--host", default="0.0.0.0",
                         help="0.0.0.0 lets your phone on the same Wi-Fi connect")
    p_serve.add_argument("--port", type=int, default=8765)
    p_serve.add_argument("--open", action="store_true",
                         help="Open the app in the web browser once it is running")
    p_add = sub.add_parser("add", help="Add and process files, folders or YouTube links")
    p_add.add_argument("paths", nargs="+", help="audio/video files, folders, or https:// links")
    p_add.add_argument("--from-step", default=None,
                       choices=["download", "extract", "separate", "transcribe", "align"],
                       help="Re-run an already added song from this step")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):  # Persian text in a Windows console or log file
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    setup_logging()

    if args.cmd == "serve":
        import uvicorn

        from .config import Settings
        from .server import create_app

        if args.open:
            _open_when_up(args.port)
        # Open pages keep a live event stream for the remote; without a limit the server
        # would wait for every tab to close before it could stop.
        uvicorn.run(create_app(announce_port=args.port), host=args.host, port=args.port,
                    log_level="info",
                    timeout_graceful_shutdown=Settings()["shutdown_timeout"])
        return 0

    from .config import Settings
    from .pipeline import Pipeline
    from .service import Service, ServiceError

    svc = Service(Settings())
    pipe = Pipeline(svc)
    failures = 0
    songs = []
    for arg in args.paths:
        path = Path(arg)
        try:
            if arg.startswith(("http://", "https://")):
                res = svc.add_url(arg, enqueue=False)
                songs += res["songs"]
                for f in res["failed"]:
                    print(f"ERROR: {f['error']}", file=sys.stderr)
                failures += len(res["failed"])
            elif path.is_dir():
                res = svc.scan_folder(path, enqueue=False)
                songs += res["songs"]
                failures += len(res["failed"])
            else:
                songs.append(svc.add_file(path, enqueue=False))
        except ServiceError as exc:
            print(f"ERROR: {arg}: {exc}", file=sys.stderr)
            failures += 1
    for song in songs:
        print(f"Processing {song['title']} ({song['id']}) ...", flush=True)
        step = args.from_step or "extract"
        if song.get("source_url") and not Path(song["source_path"]).is_file():
            step = "download"
        pipe.run_now(song["id"], step)
        done = svc.get_song(song["id"])
        if done["status"] != "ready":
            print(f"ERROR: {song['title']}: {done['error']}", file=sys.stderr)
            failures += 1
        else:
            for n in done["notices"]:
                print(f"  NOTICE: {n}")
            print(f"  ready: {len(done['lyrics']['data']['lines'])} lyric lines")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
