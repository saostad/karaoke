"""AI components installed on demand (karaoke/runtime.py), with a fake uv."""

import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from karaoke import runtime
from karaoke.config import Settings
from karaoke.runtime import Progress, Runtime, RuntimeSetupError

# What uv prints while installing, captured from a real run (stderr, not a terminal).
UV_OUTPUT = """Resolved 132 packages in 366ms
Downloading torch (2.0GiB)
Downloading transformers (11.5MiB)
 Downloaded transformers
Downloading numpy (4.8MiB)
 Downloaded numpy
 Downloaded torch
Prepared 87 packages in 1m 2s
Installed 120 packages in 3.10s
 + torch==2.15.0+cu132
"""

FAKE_UV = r'''
import os, sys, time
from pathlib import Path
args = sys.argv[1:]
Path(os.environ["FAKE_UV_ARGS"]).write_text("\n".join(args), "utf-8")
if os.environ.get("FAKE_UV_FAIL"):
    print("error: Failed to download `torch`: network unreachable", flush=True)
    sys.exit(2)
print(os.environ["FAKE_UV_OUTPUT"], flush=True)
env = Path(os.environ["UV_PROJECT_ENVIRONMENT"])
py = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
py.parent.mkdir(parents=True, exist_ok=True)
py.write_text("", "utf-8")
'''


def test_progress_follows_uv_downloads():
    p = Progress({}, set())
    seen = []
    for line in UV_OUTPUT.splitlines():
        if p.feed(line):
            seen.append((p.finished, p.total, p.current))
    gib, mib = 1024 ** 3, 1024 ** 2
    assert p.total == int(2.0 * gib) + int(11.5 * mib) + int(4.8 * mib)
    assert p.finished == p.total and p.current == ""
    assert seen[1] == (0, int(2.0 * gib) + int(11.5 * mib), "torch")  # biggest pending first
    assert not p.feed(" + torch==2.15.0+cu132")


@pytest.fixture
def rt(data_dir, tmp_path, monkeypatch):
    """A Runtime with no AI libraries in this Python and a fake uv."""
    root = tmp_path / "app"
    root.mkdir()
    (root / "uv.lock").write_text("", "utf-8")
    fake = tmp_path / "fake_uv.py"
    fake.write_text(FAKE_UV, "utf-8")
    monkeypatch.setattr(Runtime, "builtin", staticmethod(lambda: False))
    monkeypatch.setattr(runtime, "is_apple_silicon", lambda: False)
    monkeypatch.setattr(runtime, "nvidia_cuda_version", lambda: None)
    monkeypatch.setattr(Runtime, "_uv", lambda self: [sys.executable, str(fake)])
    monkeypatch.setenv("FAKE_UV_ARGS", str(tmp_path / "args.txt"))
    monkeypatch.setenv("FAKE_UV_OUTPUT", UV_OUTPUT)
    r = Runtime(Settings(), root=root)
    r.args_file = tmp_path / "args.txt"
    r.args = lambda: r.args_file.read_text("utf-8").splitlines()
    return r


def test_first_use_installs_the_cpu_build_and_reports_progress(rt):
    assert rt.status["state"] == "missing" and rt.status["variant"] == "cpu"
    python = rt.ensure()
    assert Path(python) == rt.python_for("cpu") and Path(python).exists()
    args = rt.args()
    assert args[:2] == ["sync", "--project"] and "--frozen" in args
    assert args[args.index("--extra"):] == ["--extra", "ai"]
    st = rt.status
    assert st["state"] == "ready" and st["done_bytes"] == st["total_bytes"] > 2 * 1024 ** 3
    assert (Path(python).parents[2] / "status.json").exists()  # for agents / after restart


def test_nvidia_gpu_on_windows_gets_the_cuda_build(rt, monkeypatch):
    monkeypatch.setattr(runtime.sys, "platform", "win32")
    monkeypatch.setattr(runtime, "nvidia_cuda_version", lambda: (13, 4))
    assert rt.variant() == ("cuda", "")
    rt.ensure()
    args = rt.args()
    assert args[args.index("--extra"):] == ["--extra", "ai-cuda"]


def test_only_the_nvidia_install_downloads_the_2_gb_pytorch():
    # uv.lock once had the CUDA build for every Windows PC, also those without an NVIDIA GPU
    lock = tomllib.loads((runtime.ROOT / "uv.lock").read_text("utf-8"))
    (app,) = [p for p in lock["package"] if p["name"] == "karaoke"]

    def cuda_packages(extra):
        return {d["name"] for d in app["optional-dependencies"][extra]
                if "+cu" in d.get("version", "")}

    assert cuda_packages("ai") == set()
    assert cuda_packages("ai-cuda") == {"torch", "torchvision", "torchaudio"}


def test_old_nvidia_driver_falls_back_to_cpu_with_a_notice(rt, monkeypatch, caplog):
    monkeypatch.setattr(runtime.sys, "platform", "win32")
    monkeypatch.setattr(runtime, "nvidia_cuda_version", lambda: (12, 4))
    variant, notice = rt.variant()
    assert variant == "cpu" and "CUDA 12.4" in notice and "Update the NVIDIA driver" in notice
    assert any(getattr(r, "fallback", False) for r in caplog.records)


def test_cuda_chosen_without_a_gpu_says_so(rt, monkeypatch):
    rt.settings.update({"ai_hardware": "cuda"})
    variant, notice = rt.variant()
    assert variant == "cpu" and "no NVIDIA GPU was found" in notice


def test_failed_download_is_an_error_the_user_can_retry(rt, monkeypatch):
    monkeypatch.setenv("FAKE_UV_FAIL", "1")
    with pytest.raises(RuntimeSetupError) as exc:
        rt.ensure()
    assert "Check the internet connection" in str(exc.value)
    assert "network unreachable" not in str(exc.value)  # details go to the log only
    assert rt.status["state"] == "error"
    monkeypatch.delenv("FAKE_UV_FAIL")
    assert Path(rt.ensure()).exists() and rt.status["state"] == "ready"  # retry works


def test_without_automatic_download_nothing_is_installed(rt):
    rt.settings.update({"ai_auto_install": False})
    with pytest.raises(RuntimeSetupError) as exc:
        rt.ensure()
    assert "press Download" in str(exc.value)
    assert not rt.args_file.exists()  # uv never ran
    assert not rt.python_for("cpu").exists() and rt.status["state"] == "missing"


def test_developer_setup_uses_this_python(data_dir, monkeypatch):
    monkeypatch.setattr(Runtime, "builtin", staticmethod(lambda: True))
    r = Runtime(Settings())
    assert r.ensure() == sys.executable and r.status["state"] == "builtin"


def test_nvidia_smi_cuda_version(monkeypatch):
    monkeypatch.setattr(runtime.shutil, "which", lambda name: "/usr/bin/nvidia-smi")
    out = "| NVIDIA-SMI 595.10   Driver Version: 595.10   CUDA Version: 13.2     |"
    ok = lambda *a, **k: subprocess.CompletedProcess(a, 0, out, "")  # noqa: E731
    assert runtime.nvidia_cuda_version(run=ok) == (13, 2)
    monkeypatch.setattr(runtime.shutil, "which", lambda name: None)
    assert runtime.nvidia_cuda_version(run=ok) is None


def test_later_checks_do_not_show_a_download_unless_files_come(rt, monkeypatch):
    rt.ensure()
    states = []
    real_set = rt._set
    monkeypatch.setattr(rt, "_set", lambda **f: (states.append(f.get("state")), real_set(**f)))
    monkeypatch.setenv("FAKE_UV_OUTPUT", "Resolved 132 packages in 12ms\nAudited 120 packages")
    rt.ensure()
    assert "installing" not in states and rt.status["state"] == "ready"
    states.clear()
    monkeypatch.setenv("FAKE_UV_OUTPUT", UV_OUTPUT)  # the app was updated: new files
    rt.ensure()
    assert "installing" in states and rt.status["state"] == "ready"
