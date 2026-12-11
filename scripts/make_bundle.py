"""Build the installable app for each OS from this checkout.

    uv run python scripts/make_bundle.py linux macos windows [--version 0.1.42] [--out dist]

- linux:   dist/Karaoke-<version>-Linux.tar.gz: install.sh puts Karaoke in the app menu
- macos:   dist/Karaoke-<version>-macOS.dmg with Karaoke.app (needs macOS for hdiutil)
- windows: dist/windows/ with the app's code; CI adds Karaoke.exe (installer/
           KaraokeLauncher.cs) and builds the installer with Inno Setup (installer/karaoke.iss)

Each holds a small launcher and the app's code with its lock file (about 1 MB). Everything
else (uv, Python, the libraries, the AI components, the models) is downloaded on the user's
computer when first needed.
"""

from __future__ import annotations

import argparse
import plistlib
import shutil
import subprocess
import tarfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LAUNCHERS = ROOT / "launchers"
APP_FILES = ["pyproject.toml", "uv.lock", "README.md", "LICENSE"]
BUNDLE_ID = "app.karaoke.desktop"  # karaoke/autostart.py uses it as the LaunchAgent label


def default_version() -> str:
    return tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]["version"]


def copy_app(dest: Path) -> None:
    """The app's code: what the launchers run with `python -m karaoke`."""
    dest.mkdir(parents=True)
    for name in APP_FILES:
        shutil.copy2(ROOT / name, dest / name)
    shutil.copytree(ROOT / "karaoke", dest / "karaoke",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "public", ".wrangler",
                                                  "node_modules"))  # the web player's build


def runnable(path: Path) -> None:
    path.chmod(0o755)


def build_linux(out: Path, version: str) -> Path:
    stage = out / "linux" / "Karaoke"
    shutil.rmtree(stage.parent, ignore_errors=True)
    copy_app(stage / "app")
    for name in ("karaoke.sh", "install.sh", "uninstall.sh"):
        shutil.copy2(LAUNCHERS / name, stage / name)
        runnable(stage / name)
    shutil.copy2(ROOT / "karaoke" / "static" / "app-icon.png", stage / "karaoke.png")
    target = out / f"Karaoke-{version}-Linux.tar.gz"
    def anonymous(info: tarfile.TarInfo) -> tarfile.TarInfo:
        info.uid = info.gid = 0
        info.uname = info.gname = ""
        return info
    with tarfile.open(target, "w:gz") as tar:
        tar.add(stage, arcname="Karaoke", filter=anonymous)
    return target


def build_macos_app(out: Path, version: str) -> Path:
    app = out / "macos" / "Karaoke.app"
    shutil.rmtree(app.parent, ignore_errors=True)
    contents = app / "Contents"
    (contents / "MacOS").mkdir(parents=True)
    shutil.copy2(LAUNCHERS / "karaoke.sh", contents / "MacOS" / "Karaoke")
    runnable(contents / "MacOS" / "Karaoke")
    copy_app(contents / "Resources" / "app")
    shutil.copy2(LAUNCHERS / "karaoke.icns", contents / "Resources" / "karaoke.icns")
    (contents / "Info.plist").write_bytes(plistlib.dumps({
        "CFBundleName": "Karaoke",
        "CFBundleDisplayName": "Karaoke",
        "CFBundleIdentifier": BUNDLE_ID,
        "CFBundleExecutable": "Karaoke",
        "CFBundleIconFile": "karaoke",
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": version,
        "CFBundleVersion": version,
        "LSMinimumSystemVersion": "11.0",
        "LSUIElement": True,  # lives in the menu bar: no Dock icon
        # Apple silicon: without these, macOS starts the launcher script under Rosetta and it
        # would download Intel builds of uv and Python (no AI libraries exist for those)
        "LSRequiresNativeExecution": True,
        "LSArchitecturePriority": ["arm64", "x86_64"],
        "NSHighResolutionCapable": True,
        # macOS asks once whether Karaoke may use the local network; without a yes, the TV app
        # can't find the server
        "NSLocalNetworkUsageDescription":
            "Karaoke uses your local network so your TV and phones can find it and play songs.",
        "NSBonjourServices": ["_karaoke._tcp"],  # karaoke/discovery.py SERVICE_TYPE
    }))
    return app


def build_macos(out: Path, version: str) -> Path:
    app = build_macos_app(out, version)
    (app.parent / "Applications").symlink_to("/Applications")  # drag here to install
    target = out / f"Karaoke-{version}-macOS.dmg"
    target.unlink(missing_ok=True)
    subprocess.run(["hdiutil", "create", "-quiet", "-volname", "Karaoke", "-fs", "HFS+",
                    "-srcfolder", str(app.parent), "-format", "UDZO", "-ov", str(target)],
                   check=True)
    return target


def build_windows(out: Path, version: str) -> Path:
    stage = out / "windows"
    shutil.rmtree(stage, ignore_errors=True)
    copy_app(stage / "app")
    return stage


BUILDERS = {"linux": build_linux, "macos": build_macos, "windows": build_windows}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("targets", nargs="+", choices=sorted(BUILDERS))
    ap.add_argument("--version", default=None, help="release version (default: pyproject's)")
    ap.add_argument("--out", type=Path, default=ROOT / "dist")
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    for name in args.targets:
        path = BUILDERS[name](args.out, args.version or default_version())
        size = (path.stat().st_size if path.is_file()
                else sum(p.stat().st_size for p in path.rglob("*") if p.is_file()))
        print(f"{name}: {path} ({size / 1e6:.1f} MB)")
