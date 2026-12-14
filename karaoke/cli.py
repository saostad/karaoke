"""Command line: `karaoke tray` (the desktop app), `karaoke serve`, `karaoke add <...>`."""

from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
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


def setup_logging(level: str = "INFO", log_file: Path | None = None) -> None:
    """Log to the console when there is one, and to log_file (the desktop app's log)."""
    handlers: list[logging.Handler] = []
    if sys.stderr is not None:  # pythonw (the desktop app on Windows) has no console
        handlers.append(logging.StreamHandler())
    if log_file is not None:
        handlers.append(logging.FileHandler(log_file, encoding="utf-8"))
    fmt = _ExtraFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s", "%H:%M:%S")
    for handler in handlers:
        handler.setFormatter(fmt)
    logging.basicConfig(level=level, handlers=handlers, force=True)


STD_INPUT_HANDLE = -10  # Windows API constant


def _take_stdin():
    """serve --control-stdin: the Karaoke menu's control pipe, kept for this process alone.

    Standard input becomes the null device, and that is what child processes (uv installing
    the AI components, ffmpeg) inherit. They must not inherit the pipe: on Windows a child
    that merely checks its standard input, as uv and Python do when they start, waits for as
    long as this process is reading the pipe, which is all the time it runs.
    """
    private = os.dup(sys.stdin.fileno())  # not inheritable
    null = os.open(os.devnull, os.O_RDONLY)
    try:
        os.dup2(null, 0)
    finally:
        os.close(null)
    if os.name == "nt":
        import ctypes
        import msvcrt
        from ctypes import wintypes

        set_std = ctypes.WinDLL("kernel32", use_last_error=True).SetStdHandle
        set_std.argtypes, set_std.restype = (wintypes.DWORD, wintypes.HANDLE), wintypes.BOOL
        if not set_std(STD_INPUT_HANDLE & 0xFFFFFFFF, msvcrt.get_osfhandle(0)):
            raise ctypes.WinError(ctypes.get_last_error())
    return open(private, encoding="utf-8", errors="replace")  # noqa: SIM115


def _stop_on_stdin(server, stream) -> None:
    """serve --control-stdin: stop when the Karaoke menu says "stop" or goes away (its end of
    the pipe closes however it ends), so a server is never left running on its own."""
    reason = "the Karaoke menu closed"
    for line in stream:
        if line.strip() == "stop":
            reason = "asked by the Karaoke menu"
            break
    logging.getLogger(__name__).info("stopping the server", extra={"reason": reason})
    server.should_exit = True


def _open_when_up(port: int, wait_seconds: float) -> None:
    """Open http://localhost:<port> in the browser as soon as the server accepts connections."""
    import socket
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
    parser = argparse.ArgumentParser(
        prog="karaoke",
        description="Makes karaoke of Persian, English, Spanish, Portuguese and Arabic songs")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_serve = sub.add_parser("serve", help="Start the web app")
    p_serve.add_argument("--host", default="0.0.0.0",
                         help="0.0.0.0 lets your phone on the same Wi-Fi connect")
    p_serve.add_argument("--port", type=int, default=8765)
    p_serve.add_argument("--open", action="store_true",
                         help="Open the app in the web browser once it is running")
    p_serve.add_argument("--control-stdin", action="store_true",
                         help=argparse.SUPPRESS)  # run by the Karaoke menu (karaoke tray)
    p_tray = sub.add_parser(
        "tray", help="Start the desktop app: an icon in the menu bar (macOS), next to the "
                     "clock (Windows) or in the tray (Linux) that starts, stops and "
                     "configures the server")
    p_tray.add_argument("--port", type=int, default=int(os.environ.get("KARAOKE_PORT", 8765)),
                        help="server port (default: $KARAOKE_PORT or 8765)")
    p_tray.add_argument("--background", action="store_true",
                        help="started at login: don't open the browser")
    p_tray.add_argument("--quit", action="store_true",
                        help="quit the running Karaoke menu and its server")
    p_tray.add_argument("--server", choices=["start", "stop", "restart"],
                        help="start, stop or restart the server of the running Karaoke menu")
    p_add = sub.add_parser("add", help="Add and process files, folders or YouTube links")
    p_add.add_argument("paths", nargs="+", help="audio/video files, folders, or https:// links")
    p_add.add_argument("--from-step", default=None,
                       choices=["download", "extract", "separate", "transcribe", "align"],
                       help="Re-run an already added song from this step")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):  # Persian text in a Windows console or log file
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    if args.cmd == "tray":
        from . import tray

        if args.quit or args.server:
            setup_logging()
            return tray.quit_running(args.port) if args.quit else tray.tell_running(args.server)
        return tray.main(args.port, background=args.background)  # sets up its own log
    setup_logging()

    if args.cmd == "serve":
        return serve(args.host, args.port, open_browser=args.open,
                     control_stdin=args.control_stdin)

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


def serve(host: str, port: int, open_browser: bool = False, control_stdin: bool = False) -> int:
    import uvicorn

    from .config import Settings
    from .server import create_app

    settings = Settings()
    if open_browser:
        _open_when_up(port, settings["server_start_timeout"])
    # Open pages keep a live event stream for the remote; without a limit the server would
    # wait for every tab to close before it could stop. Run by the Karaoke menu, requests
    # aren't logged one by one: its log file would grow for as long as the app runs.
    server = uvicorn.Server(uvicorn.Config(
        create_app(announce_port=port), host=host, port=port, log_level="info",
        access_log=not control_stdin, timeout_graceful_shutdown=settings["shutdown_timeout"]))
    if control_stdin:
        threading.Thread(target=_stop_on_stdin, args=(server, _take_stdin()), name="control",
                         daemon=True).start()
    server.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
