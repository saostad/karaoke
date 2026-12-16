"""Start the installed shell launcher with the restricted PATH of a macOS login agent."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

LAUNCHER = Path(__file__).resolve().parents[1] / "launchers" / "karaoke.sh"


@pytest.mark.skipif(os.name != "posix", reason="macOS and Linux shell launcher")
@pytest.mark.parametrize("private", [False, True])
def test_login_reuses_uv_without_a_network_download(tmp_path, private):
    home = tmp_path / "User Home"
    runtime = home / "Karaoke" / "runtime"
    tools = tmp_path / "system"
    tools.mkdir()

    def script(path, body):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)

    # No shell profile, uv, network tools or GUI alerts on the login PATH.
    for tool in ("dirname", "basename", "mkdir", "nohup", "sleep"):
        (tools / tool).symlink_to(shutil.which(tool))
    script(tools / "uname", "echo Darwin")
    launcher = tmp_path / "Karaoke.app" / "Contents" / "MacOS" / "Karaoke"
    launcher.parent.mkdir(parents=True)
    shutil.copyfile(LAUNCHER, launcher)
    app = launcher.parent.parent / "Resources" / "app"
    app.mkdir(parents=True)
    (app / "pyproject.toml").touch()

    user_uv = home / ".local" / "bin" / "uv"
    selected = runtime / "uv" / "uv" if private else user_uv
    script(user_uv, 'echo "$0" > "$HOME/sync"')
    if private:
        script(selected, 'echo "$0" > "$HOME/sync"')
    script(runtime / "app-env" / "bin" / "python", 'echo "$UV $*" > "$HOME/menu"')
    subprocess.run(
        ["/bin/sh", launcher, "--background"],
        env={"HOME": str(home), "PATH": str(tools), "UV_OFFLINE": "1"},
        check=True, timeout=10,
    )
    assert (home / "sync").read_text().strip() == str(selected)
    assert (home / "menu").read_text().strip() == f"{selected} -m karaoke tray --background"
