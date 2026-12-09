"""The Karaoke menu: the desktop app's icon in the macOS menu bar, the Windows notification
area (next to the clock) or the Linux tray, to start, stop and configure the server.

`karaoke tray` is what the installed app runs. The server is a child process
(`karaoke serve --control-stdin`):

- Stop ends that process and the AI worker under it, so their memory and CPU go to zero;
  only this small icon process stays, and Quit ends it too.
- Restart is a clean, fresh start.
- If this process goes away, however it ends, the server's stdin closes and the server stops
  by itself, so no server is ever left running without its icon.

One menu runs per data folder (a file lock). Starting the app again while it runs asks the
running one to open the browser, over a local connection (karaoke.ipc), which `--quit` and
the uninstallers also use to quit it cleanly.
"""

from __future__ import annotations

import io
import json
import logging
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .autostart import Autostart, AutostartError
from .config import Settings, data_dir

log = logging.getLogger(__name__)

STATIC = Path(__file__).resolve().parent / "static"
# Only while the server starts: how often to ask whether it answers yet. Once it runs (or
# is stopped) nothing polls; the icon process just waits, using no CPU.
STARTING_POLL = 0.25
PROBE_TIMEOUT = 1.0  # seconds; the server on this computer answers in milliseconds
WHERE = {"darwin": "in the menu bar", "win32": "next to the clock"}.get(sys.platform,
                                                                         "in the tray")


# ---------- the server ------------------------------------------------------------------

def probe(port: int) -> dict | None:
    """The Karaoke server's /api/runtime answer on this port, or None if none answers."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/runtime",
                                    timeout=PROBE_TIMEOUT) as resp:
            data = json.loads(resp.read())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and "state" in data else None


def port_in_use(port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(PROBE_TIMEOUT)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def server_command(port: int) -> list[str]:
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and exe.with_name("python.exe").exists():
        exe = exe.with_name("python.exe")  # the server writes its log through stdout
    return [str(exe), "-m", "karaoke", "serve", "--port", str(port), "--control-stdin"]


@dataclass(frozen=True)
class Status:
    state: str = "stopped"  # stopped | starting | running | stopping | failed
    problem: str = ""  # why it isn't running (failed), short
    address: str = ""  # what phones and the TV app open (running)

    @property
    def active(self) -> bool:
        return self.state in ("starting", "running")

    def headline(self) -> str:
        if self.state == "running":
            return "Karaoke is running" + (f" at {self.address}" if self.address else "")
        if self.state == "failed":
            return f"Not running: {self.problem}"
        return {"starting": "Karaoke is starting…", "stopping": "Karaoke is stopping…",
                "stopped": "Karaoke is stopped"}[self.state]


class ServerControl:
    """Runs `karaoke serve` as a child process.

    start/stop/restart may block (stop waits for the server to finish), so the menu calls
    them from a worker thread. on_change(status, notice) reports every change; notice is a
    message to show the user now (something went wrong, or a fallback was taken).
    """

    def __init__(self, port: int, on_change: Callable[[Status, str | None], None],
                 log_path: Path | None = None, command: list[str] | None = None,
                 settings: Callable[[], Any] = Settings):
        self.port = port
        self._on_change = on_change
        self._log_path = log_path
        self._command = command or server_command(port)
        self._settings = settings
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._stopping = False
        self.status = Status()

    def _set(self, status: Status, notice: str | None = None) -> None:
        self.status = status
        self._on_change(status, notice)

    def _port_problem(self) -> tuple[str, str] | None:
        if probe(self.port) is not None:
            return (f"another Karaoke server uses port {self.port}",
                    f"Another Karaoke server is already running on port {self.port}. Stop "
                    "it first, or start this one on another port (KARAOKE_PORT).")
        if port_in_use(self.port):
            return (f"port {self.port} is in use",
                    f"Karaoke couldn't start: port {self.port} is used by another program. "
                    "Close that program, or start Karaoke on another port (KARAOKE_PORT).")
        return None

    def start(self) -> None:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return
            if problem := self._port_problem():
                log.error("server not started", extra={"port": self.port,
                                                       "problem": problem[0]})
                self._set(Status("failed", problem[0]), problem[1])
                return
            self._stopping = False
            self._set(Status("starting"))
            try:
                self._proc = proc = self._spawn()
            except OSError:
                log.error("could not start the server process", exc_info=True,
                          extra={"command": self._command})
                self._set(Status("failed", "the server couldn't start"),
                          "Karaoke couldn't start its server. See the logs (Show logs).")
                return
        log.info("server process started", extra={"pid": proc.pid, "port": self.port})
        threading.Thread(target=self._watch, args=(proc,), name="server-watch",
                         daemon=True).start()

    def _spawn(self) -> subprocess.Popen:
        out = open(self._log_path, "ab") if self._log_path else None  # noqa: SIM115
        try:
            return subprocess.Popen(
                self._command, stdin=subprocess.PIPE, stdout=out,
                stderr=subprocess.STDOUT if out else None,
                env=os.environ | {"PYTHONUTF8": "1"},
                # Windows: a hidden console, which the AI worker and ffmpeg share, so no
                # console windows flash up while songs are processed
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        finally:
            if out is not None:
                out.close()  # the server has its own handle

    def _watch(self, proc: subprocess.Popen) -> None:
        timeout = self._settings()["server_start_timeout"]
        deadline = time.monotonic() + timeout
        while proc.poll() is None:
            if probe(self.port) is not None:
                # The first start after an install or update is slow: give it the rest of the wait
                address, notice = self._address(max(PROBE_TIMEOUT, deadline - time.monotonic()))
                with self._lock:
                    if not self._stopping:
                        self._set(Status("running", address=address), notice)
                log.info("server is running", extra={"port": self.port, "address": address})
                break
            if time.monotonic() > deadline:
                log.error("server did not answer in time; stopping it",
                          extra={"timeout_s": timeout, "port": self.port})
                with self._lock:
                    self._stopping = True
                    if self._proc is proc:
                        self._proc = None
                proc.kill()
                proc.wait()
                self._set(Status("failed", "it didn't start in time"),
                          f"The Karaoke server didn't start within {timeout:g} s. See the "
                          "logs (Show logs), then try Start again.")
                return
            time.sleep(STARTING_POLL)
        code = proc.wait()  # blocks until the server ends, without using CPU
        with self._lock:
            if self._proc is proc:
                self._proc = None
            if self._stopping:
                return  # stop() reports this
        log.error("server process ended unexpectedly", extra={"exit_code": code})
        self._set(Status("failed", f"it stopped unexpectedly (exit code {code})"),
                  f"The Karaoke server stopped unexpectedly (exit code {code}). See the logs "
                  "(Show logs), then start it again from the menu.")

    def _address(self, timeout: float) -> tuple[str, str | None]:
        """The address for phones and the TV ("" without a network), and a notice if unknown."""
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/connect",
                                        timeout=timeout) as resp:
                urls = json.loads(resp.read()).get("urls") or []
        except (OSError, ValueError) as exc:
            log.warning("could not get the phone and TV address", exc_info=True,
                        extra={"fallback": True, "error": str(exc)})
            return "", ("Karaoke is running, but its address for phones and the TV couldn't be "
                        "read. Choose Connect a phone or TV… to see it.")
        return (urls[0] if urls else ""), None

    def stop(self) -> None:
        with self._lock:
            proc = self._proc
            if proc is None or proc.poll() is not None:
                self._proc = None
                if self.status.state not in ("stopped", "failed"):
                    self._set(Status("stopped"))
                return
            self._stopping = True
        self._set(Status("stopping"))
        timeout = self._settings()["server_stop_timeout"]
        notice = None
        try:
            proc.stdin.write(b"stop\n")
            proc.stdin.close()
        except OSError as exc:  # it is already ending and closed its stdin
            log.info("server already stopping", extra={"error": str(exc)})
        try:
            proc.wait(timeout)
        except subprocess.TimeoutExpired:
            log.warning("server did not stop in time; closing it forcibly",
                        extra={"fallback": True, "timeout_s": timeout})
            proc.kill()
            proc.wait()
            notice = (f"The Karaoke server didn't stop within {timeout:g} s, so it was closed "
                      "forcibly. Songs being processed continue the next time it starts.")
        with self._lock:
            if self._proc is proc:
                self._proc = None
        log.info("server stopped", extra={"exit_code": proc.returncode})
        self._set(Status("stopped"), notice)

    def restart(self) -> None:
        self.stop()
        self.start()


# ---------- one menu per data folder ------------------------------------------------------

def runtime_dir() -> Path:
    return data_dir() / "runtime"


class InstanceLock:
    """An OS file lock held while the menu runs (released however the process ends), plus
    karaoke.ipc: the running menu's process ID and local command port."""

    def __init__(self, folder: Path):
        self.path = folder / "karaoke.lock"
        self.info_path = folder / "karaoke.ipc"
        self._fh = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.path, "a+b")  # noqa: SIM115 - held open while the menu runs
        try:
            if os.name == "nt":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:  # another menu holds it
            fh.close()
            return False
        self._fh = fh
        return True

    def release(self) -> None:
        if self._fh is not None:
            self.info_path.unlink(missing_ok=True)
            self._fh.close()  # closing releases the lock
            self._fh = None

    def write_info(self, port: int, token: str) -> None:
        tmp = self.info_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"pid": os.getpid(), "port": port, "token": token}))
        if os.name != "nt":
            tmp.chmod(0o600)  # the token: only this user may send commands
        tmp.replace(self.info_path)

    def read_info(self) -> dict | None:
        try:
            return json.loads(self.info_path.read_text())
        except (OSError, ValueError):
            return None


class CommandListener:
    """Accepts "<token> <command>" lines on 127.0.0.1 (a blocking accept: no CPU while idle)."""

    def __init__(self, handle: Callable[[str], None]):
        self.token = secrets.token_hex(16)
        self._handle = handle
        self._sock = socket.create_server(("127.0.0.1", 0))
        self.port = self._sock.getsockname()[1]
        threading.Thread(target=self._serve, name="commands", daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self._sock.accept()
            except OSError:
                return  # closed
            with conn:
                conn.settimeout(PROBE_TIMEOUT)
                try:
                    token, _, command = conn.makefile().readline().strip().partition(" ")
                    if secrets.compare_digest(token, self.token):
                        conn.sendall(b"ok\n")
                        self._handle(command)
                except OSError as exc:
                    log.warning("bad command connection", extra={"error": str(exc)})

    def close(self) -> None:
        self._sock.close()


def send_command(lock: InstanceLock, command: str) -> bool:
    """Ask the running menu to do something; False if it didn't answer."""
    info = lock.read_info()
    if not info:
        return False
    try:
        with socket.create_connection(("127.0.0.1", info["port"]), timeout=PROBE_TIMEOUT) as c:
            c.sendall(f"{info['token']} {command}\n".encode())
            return c.makefile().readline().strip() == "ok"
    except (OSError, KeyError, TypeError) as exc:
        log.warning("the running Karaoke menu did not answer",
                    extra={"command": command, "error": str(exc)})
        return False


def tell_running(command: str) -> int:
    """`karaoke tray --server start|stop|restart`: tell the running menu."""
    lock = InstanceLock(runtime_dir())
    if lock.acquire():
        lock.release()
        print("Karaoke is not running.", file=sys.stderr)
        return 1
    if not send_command(lock, command):
        print("Karaoke is running but did not answer.", file=sys.stderr)
        return 1
    return 0


def quit_running(port: int) -> int:
    """`karaoke tray --quit` (uninstallers, upgrades): quit the menu and wait for its server."""
    lock = InstanceLock(runtime_dir())
    if lock.acquire():
        lock.release()
        print("Karaoke is not running.")
        return 0
    if not send_command(lock, "quit"):
        info = lock.read_info() or {}
        pid = info.get("pid")
        if not isinstance(pid, int):
            print("Karaoke is running but could not be asked to quit.", file=sys.stderr)
            return 1
        log.warning("closing the Karaoke menu forcibly", extra={"fallback": True, "pid": pid})
        print("Karaoke didn't answer; closing it (its server stops by itself).")
        os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + Settings()["server_stop_timeout"] * 2
    while time.monotonic() < deadline:
        if lock.acquire():
            lock.release()
            if probe(port) is None:
                print("Karaoke has quit.")
                return 0
        time.sleep(STARTING_POLL)
    print("Karaoke did not quit in time.", file=sys.stderr)
    return 1


# ---------- messages, files and the browser ---------------------------------------------

def _applescript(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def alert(title: str, message: str) -> None:
    """A message box, for when there is no menu icon to show messages from."""
    if sys.stderr is not None:
        print(f"{title}: {message}", file=sys.stderr)
    try:
        if sys.platform == "win32":
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, message, title, 0x40 | 0x40000)
        elif sys.platform == "darwin":
            subprocess.run(["osascript", "-e", f"display alert {_applescript(title)} message "
                            f"{_applescript(message)}"], check=True, capture_output=True)
        elif shutil.which("zenity"):
            subprocess.run(["zenity", "--info", "--title", title, "--text", message],
                           check=False)
        elif shutil.which("notify-send"):
            subprocess.run(["notify-send", title, message], check=True)
    except (OSError, subprocess.SubprocessError) as exc:
        log.error("could not show a message box", extra={"title": title, "error": str(exc)})


def confirm(title: str, message: str, ok: str) -> bool:
    """macOS: ask with Cancel / ok buttons."""
    res = subprocess.run(
        ["osascript", "-e", f"display dialog {_applescript(message)} with title "
         f"{_applescript(title)} buttons {{\"Cancel\", {_applescript(ok)}}} default button "
         "\"Cancel\" cancel button \"Cancel\" with icon caution"],
        capture_output=True, text=True)
    return res.returncode == 0 and f"button returned:{ok}" in res.stdout


def open_path(path: Path) -> None:
    """Show a folder or open a file with its app; raises OSError when that fails."""
    if sys.platform == "win32":
        os.startfile(path)  # noqa: S606
    else:
        opener = "open" if sys.platform == "darwin" else "xdg-open"
        subprocess.run([opener, str(path)], check=True, capture_output=True)


def start_log(name: str) -> tuple[Path, str | None]:
    """This run's logs/<name>.log (the last run's becomes <name>.previous.log). Returns the
    path and a problem to log once logging is set up."""
    folder = data_dir() / "logs"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.log"
    problem = None
    if path.exists():
        try:
            path.replace(folder / f"{name}.previous.log")
        except OSError as exc:  # still open somewhere (Windows); keep adding to it
            problem = str(exc)
    return path, problem


# ---------- the menu --------------------------------------------------------------------

@dataclass
class Item:
    text: str | Callable[[], str]
    action: Callable[[], None] | None = None
    enabled: bool | Callable[[], bool] = True
    checked: Callable[[], bool] | None = None
    visible: bool = True
    default: bool = False  # what clicking the icon does (Windows, Linux)


class TrayApp:
    def __init__(self, port: int, background: bool = False, server_log: Path | None = None,
                 settings: Callable[[], Any] = Settings, autostart: Autostart | None = None,
                 control: ServerControl | None = None):
        self.port = port
        self.url = f"http://localhost:{port}/"
        self.logs = server_log.parent if server_log else None  # the menu's log is there too
        self.autostart = autostart or Autostart()
        self.control = control or ServerControl(port, self._changed, log_path=server_log,
                                                settings=settings)
        # the page to open once the server runs (None: don't open the browser)
        self._open_when_up: str | None = (
            None if background or not settings()["open_browser"] else "")
        self._jobs = ThreadPoolExecutor(1, thread_name_prefix="server")  # one at a time
        self._done = threading.Event()
        self.exit_code = 0
        self.icon: Any = None
        self._images: dict[bool, Any] = {}

    # what the menu shows -------------------------------------------------------------
    def items(self) -> list[Item | None]:
        status = lambda: self.control.status  # noqa: E731
        return [
            Item(lambda: status().headline(), enabled=False),
            Item("Open Karaoke", lambda: self.open_page(""), default=True),
            Item("Connect a phone or TV…", lambda: self.open_page("#/connect")),
            None,
            Item(lambda: "Stop server" if status().active else "Start server",
                 self.toggle_server, enabled=lambda: status().state != "stopping"),
            Item("Restart server", lambda: self._submit(self.control.restart),
                 enabled=lambda: status().active),
            None,
            Item("Settings…", lambda: self.open_page("#/settings")),
            Item("Open Karaoke folder", lambda: self.show(data_dir())),
            Item("Show logs", lambda: self.show(self.logs), visible=bool(self.logs)),
            Item("Start Karaoke when I log in", self.toggle_autostart,
                 checked=self._autostart_on),
            Item("Uninstall Karaoke…", self.uninstall, visible=self.uninstaller() is not None),
            None,
            Item("Quit Karaoke", self.quit),
        ]

    # actions -------------------------------------------------------------------------
    def _submit(self, job: Callable[[], None]) -> None:
        """Run a server action off the menu's thread, one at a time; failures are shown."""
        def run() -> None:
            try:
                job()
            except Exception:
                log.error("menu action failed", exc_info=True,
                          extra={"action": getattr(job, "__name__", str(job))})
                self.notify("Something went wrong. See the logs (Show logs).")
        self._jobs.submit(run)

    def toggle_server(self) -> None:
        self._submit(self.control.stop if self.control.status.active else self.control.start)

    def open_page(self, page: str) -> None:
        if self.control.status.state == "running":
            self._browse(page)
        else:  # start it first; the page opens once it runs
            self._open_when_up = page
            self._submit(self.control.start)

    def _browse(self, page: str) -> None:
        url = self.url + page
        if not webbrowser.open(url):
            log.warning("could not open a web browser", extra={"url": url, "fallback": True})
            self.notify(f"Couldn't open a web browser. Open {url} yourself.")

    def show(self, path: Path | None) -> None:
        if path is None:
            return
        try:
            open_path(path)
        except (OSError, subprocess.SubprocessError) as exc:
            log.error("could not open", extra={"path": str(path), "error": str(exc)})
            self.notify(f"Couldn't open {path}.")

    def _autostart_on(self) -> bool:
        try:
            return self.autostart.is_enabled()
        except OSError:
            log.error("could not read the start-at-login setting", exc_info=True)
            return False

    def toggle_autostart(self) -> None:
        on = not self._autostart_on()
        try:
            self.autostart.set_enabled(on)
        except AutostartError as exc:
            log.error("could not change start at login", exc_info=True, extra={"on": on})
            self.notify(str(exc))
        else:
            log.info("start at login changed", extra={"on": on})
        self._refresh()

    def uninstaller(self) -> Path | None:
        """The installed app's uninstaller (Windows, Linux) or app bundle (macOS)."""
        launcher = os.environ.get("KARAOKE_LAUNCHER")
        if not launcher:
            return None
        here = Path(launcher).resolve()
        if sys.platform == "win32":
            path = here.parent / "unins000.exe"
        elif sys.platform == "darwin":
            path = here.parents[2] if len(here.parents) > 2 else here
            if path.suffix != ".app":
                return None
        else:
            path = here.parent / "uninstall.sh"
        return path if path.exists() else None

    def uninstall(self) -> None:
        target = self.uninstaller()
        if target is None:
            return
        if sys.platform != "darwin":  # the uninstaller asks, then quits this menu
            try:
                subprocess.Popen([str(target)])  # noqa: S603
            except OSError:
                log.error("could not start the uninstaller", exc_info=True)
                self.notify("Couldn't start the uninstaller. See the logs (Show logs).")
            return
        if not confirm("Uninstall Karaoke", "Karaoke will be moved to the Trash. Your songs "
                       f"and settings stay in {data_dir()}; delete that folder too to remove "
                       "them and the downloaded components.", "Uninstall"):
            return
        self._submit(lambda: self._uninstall_mac(target))

    def _uninstall_mac(self, bundle: Path) -> None:
        import Foundation

        if self._autostart_on():
            self.autostart.set_enabled(False)
        self.control.stop()
        url = Foundation.NSURL.fileURLWithPath_(str(bundle))
        ok, _, err = Foundation.NSFileManager.defaultManager() \
            .trashItemAtURL_resultingItemURL_error_(url, None, None)
        if not ok:
            log.error("could not move the app to the Trash",
                      extra={"path": str(bundle), "error": str(err)})
            self.notify("Couldn't move Karaoke to the Trash. Drag it there from Applications.")
            return
        log.info("uninstalled", extra={"path": str(bundle)})
        self._finish()

    def quit(self) -> None:
        self._submit(lambda: (self.control.stop(), self._finish()))

    def command(self, command: str) -> None:
        """From another start of the app ("open"), --quit or an uninstaller ("quit"), or
        `karaoke tray --server start|stop|restart`."""
        log.info("command received", extra={"command": command})
        if command == "open":
            self.open_page("")
        elif command == "quit":
            self.quit()
        elif command in ("start", "stop", "restart"):
            self._submit(getattr(self.control, command))

    def _finish(self, code: int = 0) -> None:
        self.exit_code = code
        self._done.set()
        if self.icon is not None:
            self._ui(self.icon.stop)

    # status changes ------------------------------------------------------------------
    def _changed(self, status: Status, notice: str | None) -> None:
        if status.state == "running" and self._open_when_up is not None:
            page, self._open_when_up = self._open_when_up, None
            self._browse(page)
        if status.state == "failed":
            self._open_when_up = None
            if self.icon is None:  # no menu to start it again from: end with an error
                self._finish(1)
        self._refresh()
        if notice:
            self.notify(notice)

    def notify(self, message: str) -> None:
        icon = self.icon
        try:
            if icon is not None and icon.HAS_NOTIFICATION:
                icon.notify(message, "Karaoke")
            elif sys.platform.startswith("linux") and shutil.which("notify-send"):
                subprocess.run(["notify-send", "Karaoke", message], check=True)
            elif icon is None and sys.stderr is not None:
                print(f"Karaoke: {message}", file=sys.stderr)
        except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
            log.error("could not show a notification",
                      extra={"message": message, "error": str(exc)})

    def _refresh(self) -> None:
        icon = self.icon
        if icon is None:
            return
        status = self.control.status

        def apply() -> None:
            icon.icon = self._images[status.state in ("running", "starting")]
            icon.title = status.headline()
            icon.update_menu()
        self._ui(apply)

    @staticmethod
    def _ui(fn: Callable[[], None]) -> None:
        """Run on the menu's thread (AppKit only allows that on macOS)."""
        if sys.platform == "darwin":
            from PyObjCTools import AppHelper

            AppHelper.callAfter(fn)
        else:
            fn()

    # running -------------------------------------------------------------------------
    def create_icon(self) -> None:
        """Raises when this desktop has no menu bar or tray to put an icon in."""
        import pystray

        self._images = _images()
        menu = pystray.Menu(*(_menu_item(pystray, it) for it in self.items()))
        self.icon = _icon_class()("karaoke", self._images[False], "Karaoke", menu)

    def run(self) -> None:
        """Show the icon and start the server; returns after Quit."""
        if sys.platform == "darwin":
            import AppKit  # a menu bar app: no Dock icon

            AppKit.NSApplication.sharedApplication().setActivationPolicy_(
                AppKit.NSApplicationActivationPolicyAccessory)

        def setup(icon: Any) -> None:
            icon.visible = True
            log.info("menu icon is shown", extra={"where": WHERE})
            self._refresh()
            self._submit(self.control.start)
        try:
            self.icon.run(setup=setup)
        finally:
            self._done.set()
            self.control.stop()

    def run_headless(self) -> None:
        """No menu icon: run the server until Ctrl+C, --quit, or it fails."""
        self._submit(self.control.start)
        try:
            if os.name == "nt":  # waits can't be interrupted by Ctrl+C on Windows
                while not self._done.wait(1.0):
                    pass
            else:
                self._done.wait()
        except KeyboardInterrupt:
            log.info("Ctrl+C: stopping")
        finally:
            self.control.stop()


def _menu_item(pystray: Any, item: Item | None) -> Any:
    if item is None:
        return pystray.Menu.SEPARATOR
    text, enabled, checked, action = item.text, item.enabled, item.checked, item.action
    return pystray.MenuItem(
        (lambda _: text()) if callable(text) else text,
        (lambda _icon, _item: action()) if action else None,
        checked=(lambda _: checked()) if checked else None,
        enabled=(lambda _: enabled()) if callable(enabled) else enabled,
        visible=item.visible, default=item.default)


def _images() -> dict[bool, Any]:
    """The icon when the server runs (True) and, dimmed, when it doesn't (False)."""
    from PIL import Image, ImageOps

    if sys.platform == "darwin":  # a template image: macOS colors it for the menu bar
        on = Image.open(STATIC / "tray-template.png").convert("RGBA")
        off = on.copy()
    else:
        on = Image.open(STATIC / "app-icon.png").convert("RGBA").resize((64, 64),
                                                                         Image.LANCZOS)
        off = ImageOps.grayscale(on).convert("RGBA")
    off.putalpha(on.getchannel("A").point(lambda a: a * 45 // 100))
    return {True: on, False: off}


def _icon_class() -> Any:
    import pystray

    if sys.platform != "darwin":
        return pystray.Icon
    import AppKit
    import Foundation

    class MacIcon(pystray.Icon):
        """Draws the icon as a sharp template image (pystray draws a blurry bitmap)."""

        def _assert_image(self) -> None:
            if self._icon_image is not None:
                return
            buf = io.BytesIO()
            self._icon.save(buf, "png")
            image = AppKit.NSImage.alloc().initWithData_(Foundation.NSData(buf.getvalue()))
            image.setSize_((self._icon.width / 2, self._icon.height / 2))  # drawn at 2x
            image.setTemplate_(True)
            self._icon_image = image
            self._status_item.button().setImage_(image)

    return MacIcon


# ---------- entry point -----------------------------------------------------------------

def main(port: int, background: bool = False) -> int:
    from .cli import setup_logging

    lock = InstanceLock(runtime_dir())
    if not lock.acquire():  # already running: show it instead
        setup_logging()
        if not background and not send_command(lock, "open"):
            alert("Karaoke is already running",
                  f"Use the Karaoke icon {WHERE} to start or stop it.")
        return 0
    listener = None
    try:
        # two files: on Windows two processes writing one file overwrite each other's lines
        log_path, log_problem = start_log("karaoke")
        server_log, server_log_problem = start_log("server")
        setup_logging(log_file=log_path)
        for path, problem in ((log_path, log_problem), (server_log, server_log_problem)):
            if problem:
                log.warning("could not keep the previous log; adding to it",
                            extra={"fallback": True, "log": path.name, "error": problem})
        log.info("Karaoke menu starting", extra={"port": port, "background": background,
                                                 "data_dir": str(data_dir())})
        app = TrayApp(port, background=background, server_log=server_log)
        listener = CommandListener(app.command)
        lock.write_info(listener.port, listener.token)
        try:
            app.create_icon()
        except Exception as exc:
            log.warning("no menu icon on this desktop; running the server without it",
                        exc_info=True, extra={"fallback": True, "error": str(exc)})
            threading.Thread(target=alert, daemon=True, args=(
                "Karaoke", f"Karaoke couldn't show its icon {WHERE} on this desktop, so it "
                f"runs without it at {app.url}. Stop it with Ctrl+C in its terminal or "
                "`karaoke tray --quit`.")).start()
            app.run_headless()
        else:
            app.run()
        return app.exit_code
    finally:
        if listener is not None:
            listener.close()
        lock.release()
