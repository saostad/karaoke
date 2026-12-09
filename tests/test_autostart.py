"""Start at login (karaoke/autostart.py) for each OS, against fakes of the real stores."""

import plistlib
import shlex
import sys

import pytest

from karaoke.autostart import RUN_KEY, Autostart, AutostartError


class FakeWinreg:
    """Behaves like the winreg module for the calls made: missing keys and values raise
    FileNotFoundError, keys are context managers."""

    HKEY_CURRENT_USER = "HKCU"
    KEY_SET_VALUE = 2
    REG_SZ = 1

    def __init__(self):
        self.keys: dict[str, dict[str, str]] = {}

    class _Key:
        def __init__(self, values):
            self.values = values

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def OpenKey(self, root, path):  # noqa: N802
        if path not in self.keys:
            raise FileNotFoundError(path)
        return self._Key(self.keys[path])

    def CreateKeyEx(self, root, path, reserved, access):  # noqa: N802
        return self._Key(self.keys.setdefault(path, {}))

    def QueryValueEx(self, key, name):  # noqa: N802
        if name not in key.values:
            raise FileNotFoundError(name)
        return key.values[name], self.REG_SZ

    def SetValueEx(self, key, name, reserved, kind, value):  # noqa: N802
        assert kind == self.REG_SZ and isinstance(value, str)
        key.values[name] = value

    def DeleteValue(self, key, name):  # noqa: N802
        if name not in key.values:
            raise FileNotFoundError(name)
        del key.values[name]


def test_windows_run_value(tmp_path):
    reg = FakeWinreg()
    launcher = r"C:\Users\Sam\AppData\Local\Programs\Karaoke\Karaoke.exe"
    a = Autostart("win32", tmp_path, {"KARAOKE_LAUNCHER": launcher}, winreg=reg)
    assert not a.is_enabled()
    a.set_enabled(True)
    assert a.is_enabled()
    assert reg.keys[RUN_KEY]["Karaoke"] == f"{launcher} --background"
    a.set_enabled(False)
    a.set_enabled(False)  # already off
    assert not a.is_enabled()


def test_macos_launch_agent(tmp_path):
    exe = "/Applications/Karaoke.app/Contents/MacOS/Karaoke"
    a = Autostart("darwin", tmp_path, {"KARAOKE_LAUNCHER": exe, "KARAOKE_PORT": "8800"})
    a.set_enabled(True)
    agent = plistlib.loads(a.plist_path.read_bytes())
    assert a.plist_path.parent == tmp_path / "Library" / "LaunchAgents"
    assert agent["ProgramArguments"] == [exe, "--background"] and agent["RunAtLoad"]
    assert agent["AbandonProcessGroup"]  # the launcher exits once the menu runs
    assert agent["EnvironmentVariables"] == {"KARAOKE_PORT": "8800"}
    assert a.is_enabled()
    a.set_enabled(False)
    assert not a.is_enabled()


def test_macos_app_must_be_moved_out_of_its_download_first(tmp_path):
    exe = "/private/var/folders/x/AppTranslocation/1234/d/Karaoke.app/Contents/MacOS/Karaoke"
    a = Autostart("darwin", tmp_path, {"KARAOKE_LAUNCHER": exe})
    with pytest.raises(AutostartError, match="Applications folder"):
        a.set_enabled(True)
    assert not a.is_enabled()


def test_linux_autostart_entry(tmp_path):
    exe = "/home/sam/my apps/karaoke/karaoke.sh"
    env = {"KARAOKE_LAUNCHER": exe, "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
           "KARAOKE_DATA_DIR": "/data/karaoke songs"}
    a = Autostart("linux", tmp_path, env)
    a.set_enabled(True)
    entry = (tmp_path / "cfg" / "autostart" / "karaoke.desktop").read_text()
    exec_line = next(line for line in entry.splitlines() if line.startswith("Exec="))
    assert shlex.split(exec_line[5:]) == ["env", "KARAOKE_DATA_DIR=/data/karaoke songs", exe,
                                          "--background"]
    a.set_enabled(False)
    assert not a.is_enabled()


def test_from_a_checkout_it_runs_this_python(tmp_path):
    assert Autostart("linux", tmp_path, {}).command() == [
        sys.executable, "-m", "karaoke", "tray", "--background"]


def test_write_failure_is_a_user_message(tmp_path):
    blocker = tmp_path / "Library"
    blocker.write_text("not a folder")
    a = Autostart("darwin", tmp_path, {"KARAOKE_LAUNCHER": "/Applications/K.app/x"})
    with pytest.raises(AutostartError, match="Couldn't change"):
        a.set_enabled(True)
