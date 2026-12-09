"""Start Karaoke when the user logs in, per user and without admin rights.

- Windows: a value under HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run
- macOS: a LaunchAgent in ~/Library/LaunchAgents
- Linux: an XDG autostart entry in ~/.config/autostart

The command is the launcher the app was started with (KARAOKE_LAUNCHER, set by Karaoke.exe,
Karaoke.app and karaoke.sh, which set up the environment first) with --background, so it
starts quietly in the menu bar or next to the clock.
"""

from __future__ import annotations

import os
import plistlib
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

NAME = "Karaoke"
LABEL = "app.karaoke.desktop"  # LaunchAgent label, the same as the app's bundle identifier
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
# Settings the launchers read; passed on so a login start uses the same data folder and port.
CARRIED_ENV = ("KARAOKE_DATA_DIR", "KARAOKE_PORT")


class AutostartError(Exception):
    """A user-facing reason why start-at-login can't be changed."""


class Autostart:
    def __init__(self, platform: str = sys.platform, home: Path | None = None,
                 env: dict[str, str] | None = None, winreg: Any = None):
        self.platform = platform
        self.home = home or Path.home()
        self.env = dict(os.environ if env is None else env)
        self._winreg = winreg

    # the command ---------------------------------------------------------------------
    def command(self) -> list[str]:
        launcher = self.env.get("KARAOKE_LAUNCHER")
        if not launcher:  # run from a checkout (`uv run karaoke tray`)
            return [sys.executable, "-m", "karaoke", "tray", "--background"]
        if "/AppTranslocation/" in launcher:
            # macOS runs a downloaded app from a temporary, read-only copy until it is moved
            raise AutostartError("Move Karaoke to the Applications folder, open it from "
                                 "there, then turn this on.")
        return [launcher, "--background"]

    def carried_env(self) -> dict[str, str]:
        return {k: self.env[k] for k in CARRIED_ENV if self.env.get(k)}

    # state ---------------------------------------------------------------------------
    def is_enabled(self) -> bool:
        if self.platform == "win32":
            return self._read_run_value() is not None
        if self.platform == "darwin":
            return self.plist_path.exists()
        return self.desktop_path.exists()

    def set_enabled(self, on: bool) -> None:
        try:
            if self.platform == "win32":
                self._write_run_value(subprocess.list2cmdline(self.command()) if on else None)
            elif self.platform == "darwin":
                self._write_file(self.plist_path, self._plist() if on else None)
            else:
                self._write_file(self.desktop_path, self._desktop_entry() if on else None)
        except OSError as exc:
            raise AutostartError("Couldn't change starting at login. See the log.") from exc

    # macOS ---------------------------------------------------------------------------
    @property
    def plist_path(self) -> Path:
        return self.home / "Library" / "LaunchAgents" / f"{LABEL}.plist"

    def _plist(self) -> bytes:
        agent: dict[str, Any] = {
            "Label": LABEL, "ProgramArguments": self.command(), "RunAtLoad": True,
            "ProcessType": "Interactive", "LimitLoadToSessionType": "Aqua",
            # the launcher starts the menu as its own process and exits: keep the menu
            "AbandonProcessGroup": True,
        }
        if env := self.carried_env():
            agent["EnvironmentVariables"] = env
        return plistlib.dumps(agent)

    # Linux ---------------------------------------------------------------------------
    @property
    def desktop_path(self) -> Path:
        config = self.env.get("XDG_CONFIG_HOME") or str(self.home / ".config")
        return Path(config) / "autostart" / "karaoke.desktop"

    def _desktop_entry(self) -> bytes:
        env = [f"{k}={v}" for k, v in self.carried_env().items()]
        exec_line = shlex.join((["env", *env] if env else []) + self.command())
        return (f"[Desktop Entry]\nType=Application\nName={NAME}\n"
                f"Comment=Start Karaoke in the tray\nExec={exec_line}\nTerminal=false\n"
                "X-GNOME-Autostart-enabled=true\n").encode()

    @staticmethod
    def _write_file(path: Path, content: bytes | None) -> None:
        if content is None:
            path.unlink(missing_ok=True)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(content)
        tmp.replace(path)

    # Windows -------------------------------------------------------------------------
    @property
    def winreg(self) -> Any:
        if self._winreg is None:
            import winreg

            self._winreg = winreg
        return self._winreg

    def _read_run_value(self) -> str | None:
        reg = self.winreg
        try:
            with reg.OpenKey(reg.HKEY_CURRENT_USER, RUN_KEY) as key:
                return reg.QueryValueEx(key, NAME)[0]
        except FileNotFoundError:
            return None

    def _write_run_value(self, command: str | None) -> None:
        reg = self.winreg
        with reg.CreateKeyEx(reg.HKEY_CURRENT_USER, RUN_KEY, 0, reg.KEY_SET_VALUE) as key:
            if command is None:
                try:
                    reg.DeleteValue(key, NAME)
                except FileNotFoundError:
                    return  # already off
            else:
                reg.SetValueEx(key, NAME, 0, reg.REG_SZ, command)
