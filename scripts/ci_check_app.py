"""CI: check an installed Karaoke the way a user uses it (.github/workflows/ci.yml).

    python scripts/ci_check_app.py running <data_dir> <port> <app_code_dir> [--expect-icon]
    python scripts/ci_check_app.py quit <data_dir> <port>

running: the app answers, its menu icon is shown (--expect-icon; otherwise the log must say
         why not), the AI components install on demand, and the menu's Stop server ends the
         server process (memory and CPU back to zero) and Start server brings it back.
quit:    after `--quit` nothing answers and no Karaoke process is left.

Only the standard library: it runs with the runner's Python, not the app's.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

WAIT_UP = 600  # seconds: the first start downloads Python and the app's libraries
WAIT_AI = 900  # seconds: the AI components (over 100 MB of PyTorch on CPU)


def fail(message: str, data: Path | None = None) -> None:
    print(f"FAIL: {message}", flush=True)
    if data is not None:
        for name in ("launcher.log", "karaoke.log", "server.log"):
            log = data / "logs" / name
            print(f"----- {log}\n{log.read_text('utf-8', 'replace') if log.exists() else '(none)'}")
    sys.exit(1)


def get(port: int, path: str) -> dict | None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as resp:
            return json.loads(resp.read())
    except (OSError, ValueError):
        return None


def wait(cond, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(1)
    return False


def karaoke_processes() -> list[str]:
    if os.name == "nt":
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process | ForEach-Object { $_.CommandLine }"],
            capture_output=True, text=True, check=True).stdout
    else:
        out = subprocess.run(["ps", "-axo", "command"], capture_output=True, text=True,
                             check=True).stdout
    return [line.strip() for line in out.splitlines()
            if "-m karaoke" in line and ("serve" in line or "tray" in line)]


def app_python(data: Path) -> str:
    env = data / "runtime" / "app-env"
    return str(env / "Scripts" / "python.exe" if os.name == "nt" else env / "bin" / "python")


def tell(data: Path, code: Path, command: str) -> None:
    env = os.environ | {"KARAOKE_DATA_DIR": str(data), "PYTHONPATH": str(code)}
    res = subprocess.run([app_python(data), "-m", "karaoke", "tray", "--server", command],
                         env=env, capture_output=True, text=True)
    if res.returncode:
        fail(f"--server {command}: {res.stdout}{res.stderr}", data)


def running(data: Path, port: int, code: Path, expect_icon: bool) -> None:
    for module in (
        "radio.py", "radio_checks.py", "config.py", "georgia.py", "web.py",
        "bulletins.py", "news_quality.py", "persian_asr.py", "persian_vowels.py",
        "persian_singing.py", "transcribe.py", "persian_selector.json",
        "persian_acoustic.safetensors", "persian_spacing.safetensors",
    ):
        installed = code / "karaoke" / module
        source = Path(__file__).resolve().parents[1] / "karaoke" / module
        if not installed.is_file() or installed.read_bytes() != source.read_bytes():
            fail(f"Installed radio module differs from the release source: {module}")
    print("Installed radio and Persian reading checks match the release source.")
    if not wait(lambda: get(port, "/api/runtime") is not None, WAIT_UP):
        fail(f"the app did not answer on port {port}", data)
    print("the app answers:", get(port, "/api/runtime"))
    log = (data / "logs" / "karaoke.log").read_text("utf-8", "replace")
    if "menu icon is shown" in log:
        print("the menu icon is shown")
    elif expect_icon:
        fail("the menu icon was not shown", data)
    elif "no menu icon on this desktop" in log:
        print("no menu icon on this desktop (expected without a display); running without it")
    else:
        fail("the log says neither that the icon is shown nor why not", data)

    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/runtime/install", data=b"",
                                 method="POST")
    urllib.request.urlopen(req, timeout=30).close()
    if not wait(lambda: (get(port, "/api/runtime") or {}).get("state") in ("ready", "error"),
                WAIT_AI):
        fail(f"the AI components did not finish installing: {get(port, '/api/runtime')}", data)
    state = get(port, "/api/runtime")
    print("AI components:", state)
    if state["state"] != "ready":
        fail("the AI components did not install", data)

    tell(data, code, "stop")
    if not wait(lambda: get(port, "/api/runtime") is None
                and not any("serve" in p for p in karaoke_processes()), 60):
        fail(f"Stop server left the server running: {karaoke_processes()}", data)
    print("Stop server: the server process is gone; left running:", karaoke_processes())
    tell(data, code, "start")
    if not wait(lambda: get(port, "/api/runtime") is not None, 120):
        fail("Start server did not bring the server back", data)
    print("Start server: the server answers again")


def quit_(data: Path, port: int) -> None:
    if not wait(lambda: get(port, "/api/runtime") is None and not karaoke_processes(), 60):
        fail(f"after --quit still running: {karaoke_processes()}", data)
    print("after --quit: nothing answers and no Karaoke process is left")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # logs on a cp1252 console
    phase, data_dir, port_s = sys.argv[1:4]
    data_path, port_n = Path(data_dir), int(port_s)
    if phase == "running":
        running(data_path, port_n, Path(sys.argv[4]), "--expect-icon" in sys.argv)
    elif phase == "quit":
        quit_(data_path, port_n)
    else:
        fail(f"unknown phase {phase}")
