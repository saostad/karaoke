"""The Karaoke menu (karaoke/tray.py): the server child process, one menu per data folder,
its local commands, and what the menu shows. The icon itself (pystray) is not created."""

import io
import json
import socket
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from karaoke import cli, tray

# Behaves like `karaoke serve --control-stdin` for the parts the menu relies on: answers
# /api/runtime and /api/connect, and exits when stdin says "stop" or closes.
FAKE_SERVER = textwrap.dedent("""
    import json, socketserver, sys, threading, time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    port, mode = int(sys.argv[1]), sys.argv[2]
    if mode == "never-up":
        time.sleep(60)
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/api/connect" and mode == "slow-address":
                time.sleep(0.8)
            if self.path == "/api/connect" and mode == "no-address":
                return self.send_error(500)
            body = {"/api/runtime": {"state": "ready"},
                    "/api/connect": {"urls": [f"http://192.168.0.10:{port}/"]}}.get(self.path)
            self.send_response(200 if body else 404)
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())
        def log_message(self, *a):
            pass
    class Server(ThreadingHTTPServer):
        def server_bind(self):  # without HTTPServer's host name lookup (slow on some Macs)
            socketserver.TCPServer.server_bind(self)
            self.server_name, self.server_port = "localhost", port
    srv = Server(("127.0.0.1", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    if mode == "crash":
        time.sleep(0.5)
        sys.exit(3)
    for line in sys.stdin:
        if line.strip() == "stop":
            break
    if mode == "ignore-stop":
        time.sleep(60)
    srv.shutdown()
""")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def settings(**over):
    values = {"server_start_timeout": 10.0, "server_stop_timeout": 5.0, "open_browser": True}
    values.update(over)
    return lambda: values


class Recorder:
    def __init__(self):
        self.changes = []

    def __call__(self, status, notice):
        self.changes.append((status, notice))

    @property
    def states(self):
        return [s.state for s, _ in self.changes]


def wait_for(cond, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def fake(tmp_path):
    script = tmp_path / "fake_server.py"
    script.write_text(FAKE_SERVER)
    made = []

    def make(mode="normal", **over):
        port = free_port()
        rec = Recorder()
        ctl = tray.ServerControl(port, rec, log_path=tmp_path / "server.log",
                                 command=[sys.executable, str(script), str(port), mode],
                                 settings=settings(**over))
        made.append(ctl)
        return ctl, rec

    yield make
    for ctl in made:  # leave no process behind
        proc = ctl._proc
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.wait()


def test_start_then_stop_leaves_nothing_running(fake, tmp_path):
    ctl, rec = fake()
    ctl.start()
    assert wait_for(lambda: ctl.status.state == "running"), (tmp_path / "server.log").read_text()
    assert ctl.status.address.startswith("http://192.168.0.10:")
    proc = ctl._proc
    ctl.stop()
    assert proc.poll() == 0  # ended on its own after "stop"
    assert tray.probe(ctl.port) is None and ctl._proc is None
    assert rec.states == ["starting", "running", "stopping", "stopped"]
    assert all(n is None for _, n in rec.changes)


def test_the_address_is_shown_after_a_slow_first_start(fake, monkeypatch):
    monkeypatch.setattr(tray, "PROBE_TIMEOUT", 0.4)  # shorter than the address takes
    ctl, rec = fake("slow-address")
    ctl.start()
    assert wait_for(lambda: ctl.status.state == "running")
    assert ctl.status.address.startswith("http://192.168.0.10:")
    assert rec.changes[-1][1] is None
    ctl.stop()


def test_the_user_is_told_when_the_address_is_unknown(fake):
    ctl, rec = fake("no-address")
    ctl.start()
    assert wait_for(lambda: ctl.status.state == "running")
    assert ctl.status.address == "" and "Connect a phone or TV" in rec.changes[-1][1]
    ctl.stop()


def test_restart_starts_a_new_process(fake):
    ctl, _ = fake()
    ctl.start()
    assert wait_for(lambda: ctl.status.state == "running")
    first = ctl._proc
    ctl.restart()
    assert first.poll() is not None
    assert wait_for(lambda: ctl.status.state == "running") and ctl._proc is not first
    ctl.stop()


def test_a_server_that_does_not_stop_is_closed_and_the_user_told(fake):
    ctl, rec = fake("ignore-stop", server_stop_timeout=0.5)
    ctl.start()
    assert wait_for(lambda: ctl.status.state == "running")
    proc = ctl._proc
    ctl.stop()
    assert proc.poll() is not None and ctl.status.state == "stopped"
    status, notice = rec.changes[-1]
    assert "closed forcibly" in notice


def test_server_crash_is_reported(fake):
    ctl, rec = fake("crash")
    ctl.start()
    assert wait_for(lambda: ctl.status.state == "failed")
    assert "exit code 3" in ctl.status.problem
    assert "stopped unexpectedly" in rec.changes[-1][1]


def test_a_server_that_never_answers_is_stopped_after_the_wait(fake):
    ctl, rec = fake("never-up", server_start_timeout=0.6)
    ctl.start()
    proc = ctl._proc
    assert wait_for(lambda: ctl.status.state == "failed")
    assert proc.poll() is not None
    assert "didn't start within 0.6 s" in rec.changes[-1][1]


def test_port_used_by_another_program(fake):
    ctl, rec = fake()
    with socket.create_server(("127.0.0.1", ctl.port)):
        ctl.start()
    assert ctl.status.state == "failed" and ctl._proc is None
    assert f"port {ctl.port} is in use" in ctl.status.headline()
    assert "another port" in rec.changes[-1][1]


def test_the_real_server_stops_when_asked(tmp_path, monkeypatch):
    monkeypatch.setenv("KARAOKE_DATA_DIR", str(tmp_path))
    (tmp_path / "settings.json").write_text(json.dumps({"tv_discovery": False}))
    port = free_port()
    ctl = tray.ServerControl(port, Recorder(), log_path=tmp_path / "server.log",
                             settings=settings(server_start_timeout=60.0))
    try:
        ctl.start()
        assert wait_for(lambda: ctl.status.state != "starting", 60.0)
        assert ctl.status.state == "running", (tmp_path / "server.log").read_text()
        proc = ctl._proc
        ctl.stop()
        assert proc.returncode == 0
        log = (tmp_path / "server.log").read_text()
        assert "asked by the Karaoke menu" in log and "GET /api/runtime" not in log
    finally:
        if ctl._proc is not None:
            ctl._proc.kill()


def test_stop_on_stdin_reacts_to_stop_and_to_the_menu_going_away():
    class Server:
        should_exit = False

    for stream in (io.StringIO("hello\nstop\n"), io.StringIO("")):
        server = Server()
        cli._stop_on_stdin(server, stream)
        assert server.should_exit


TAKES_STDIN = textwrap.dedent("""
    import subprocess, sys
    from karaoke.cli import _take_stdin
    control = _take_stdin()
    child = subprocess.run([sys.executable, "-c", "import sys; print(repr(sys.stdin.read()))"],
                           stdout=subprocess.PIPE, text=True, timeout=20)
    print(child.stdout.strip(), repr(control.readline()))
""")


def test_programs_the_server_runs_do_not_get_the_menus_pipe():
    # A child that inherited it would read the menu's "stop"; on Windows it hung instead,
    # for as long as the server read the pipe (installing the AI components never ended).
    res = subprocess.run([sys.executable, "-c", TAKES_STDIN], input="stop\n",
                         capture_output=True, text=True, timeout=30,
                         cwd=Path(cli.__file__).parents[1])
    assert res.returncode == 0, res.stderr
    assert res.stdout.split() == ["''", "'stop\\n'"]  # the child: nothing; the server: stop


# ---------- one menu per data folder --------------------------------------------------

def test_only_one_menu_per_data_folder(tmp_path):
    first, second = tray.InstanceLock(tmp_path), tray.InstanceLock(tmp_path)
    assert first.acquire()
    try:
        assert not second.acquire()
    finally:
        first.release()
    assert second.acquire()
    second.release()


def test_commands_reach_the_running_menu_only_with_its_token(tmp_path):
    got = []
    lock = tray.InstanceLock(tmp_path)
    assert lock.acquire()
    listener = tray.CommandListener(got.append)
    try:
        lock.write_info(listener.port, listener.token)
        assert tray.send_command(lock, "open")
        info = lock.read_info()
        lock.info_path.write_text(json.dumps(info | {"token": "wrong"}))
        assert not tray.send_command(lock, "quit")
        assert wait_for(lambda: got == ["open"], 2.0)
    finally:
        listener.close()
        lock.release()
    assert not lock.info_path.exists()


def test_quit_when_nothing_runs(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("KARAOKE_DATA_DIR", str(tmp_path))
    assert tray.quit_running(free_port()) == 0
    assert "not running" in capsys.readouterr().out


# ---------- what the menu shows and does ----------------------------------------------

class FakeControl:
    def __init__(self):
        self.status = tray.Status()
        self.calls = []
        self.on_change = None

    def start(self):
        self.calls.append("start")
        self.status = tray.Status("running", address="http://192.168.0.10:8765/")
        self.on_change(self.status, None)

    def stop(self):
        self.calls.append("stop")
        self.status = tray.Status("stopped")
        self.on_change(self.status, None)

    def restart(self):
        self.stop()
        self.start()


class FakeAutostart:
    def __init__(self):
        self.on = False

    def is_enabled(self):
        return self.on

    def set_enabled(self, on):
        self.on = on


def make_app(monkeypatch, background=False, **over):
    opened = []
    monkeypatch.setattr(tray.webbrowser, "open", lambda url: opened.append(url) or True)
    control = FakeControl()
    app = tray.TrayApp(8765, background=background, settings=settings(**over),
                       autostart=FakeAutostart(), control=control)
    control.on_change = app._changed
    return app, control, opened


def menu_texts(app):
    out = []
    for it in app.items():
        if it is None:
            out.append("---")
        elif it.visible:
            text = it.text() if callable(it.text) else it.text
            enabled = it.enabled() if callable(it.enabled) else it.enabled
            out.append(text + ("" if enabled else " (disabled)"))
    return out


def test_menu_follows_the_server(monkeypatch):
    app, control, _ = make_app(monkeypatch)
    texts = menu_texts(app)
    assert texts[0] == "Karaoke is stopped (disabled)"
    assert "Start server" in texts and "Restart server (disabled)" in texts
    control.status = tray.Status("running", address="http://192.168.0.10:8765/")
    texts = menu_texts(app)
    assert texts[0] == "Karaoke is running at http://192.168.0.10:8765/ (disabled)"
    assert "Stop server" in texts and "Restart server" in texts
    control.status = tray.Status("failed", "port 8765 is in use")
    assert menu_texts(app)[0] == "Not running: port 8765 is in use (disabled)"


def test_the_server_and_the_menu_log_to_their_own_files(tmp_path, monkeypatch):
    monkeypatch.setenv("KARAOKE_DATA_DIR", str(tmp_path))
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "server.log").write_text("last run")
    menu_log, problem = tray.start_log("karaoke")
    server_log, server_problem = tray.start_log("server")
    assert (menu_log, server_log) == (logs / "karaoke.log", logs / "server.log")
    assert problem is server_problem is None and not server_log.exists()
    assert (logs / "server.previous.log").read_text() == "last run"

    shown = []
    monkeypatch.setattr(tray, "open_path", shown.append)
    app = tray.TrayApp(8765, server_log=server_log, settings=settings(),
                       autostart=FakeAutostart(), control=FakeControl())
    (show,) = [it for it in app.items() if it and it.text == "Show logs"]
    show.action()
    assert shown == [logs]


def test_opening_a_page_starts_the_server_first(monkeypatch):
    app, control, opened = make_app(monkeypatch, background=True)
    app.open_page("#/settings")
    app._jobs.shutdown(wait=True)
    assert control.calls == ["start"]
    assert opened == ["http://localhost:8765/#/settings"]


def test_browser_opens_once_when_started_by_the_user(monkeypatch):
    app, control, opened = make_app(monkeypatch)
    control.start()
    control.restart()
    assert opened == ["http://localhost:8765/"]
    app2, control2, opened2 = make_app(monkeypatch, background=True)
    control2.start()
    assert opened2 == []  # started at login
    app3, control3, opened3 = make_app(monkeypatch, open_browser=False)
    control3.start()
    assert opened3 == []  # turned off in Settings


def test_toggle_server_and_quit(monkeypatch):
    app, control, _ = make_app(monkeypatch, background=True)
    app.toggle_server()
    app._jobs.submit(lambda: None).result()
    app.toggle_server()
    app.command("quit")
    app._jobs.shutdown(wait=True)
    assert control.calls == ["start", "stop", "stop"]
    assert app._done.is_set() and app.exit_code == 0


def test_server_commands_from_the_command_line(monkeypatch):
    app, control, _ = make_app(monkeypatch, background=True)
    for command in ("start", "stop", "restart"):
        app.command(command)
    app._jobs.shutdown(wait=True)
    assert control.calls == ["start", "stop", "stop", "start"]


def test_start_at_login_toggle(monkeypatch):
    app, _, _ = make_app(monkeypatch)
    item = next(it for it in app.items() if it and it.text == "Start Karaoke when I log in")
    assert item.checked() is False
    item.action()
    assert item.checked() is True


def test_without_an_icon_a_failed_server_ends_the_app(monkeypatch):
    app, _, _ = make_app(monkeypatch)
    app._changed(tray.Status("failed", "port 8765 is in use"), "Karaoke couldn't start.")
    assert app._done.is_set() and app.exit_code == 1


def test_menu_icon_images_exist_and_dim_when_stopped():
    images = tray._images()
    on, off = images[True], images[False]
    assert on.size == off.size
    assert off.getchannel("A").getextrema()[1] < on.getchannel("A").getextrema()[1]


def test_server_command_runs_this_python():
    cmd = tray.server_command(8765)
    assert cmd[1:] == ["-m", "karaoke", "serve", "--port", "8765", "--control-stdin"]
    out = subprocess.run([cmd[0], "-c", "import karaoke.cli"], capture_output=True)
    assert out.returncode == 0
