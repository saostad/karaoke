"""Build the downloadable app: dist/Karaoke-<version>.zip (about 1 MB).

    uv run python scripts/make_bundle.py [out_dir] [--version 0.1.42]

The zip holds the starters (Karaoke.cmd for Windows, Karaoke.command for macOS, karaoke.sh
for Linux) and the app code with its lock file. Everything else (uv, Python, the libraries,
the AI components, the models) is downloaded on the user's computer when first needed.
"""

from __future__ import annotations

import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP_FILES = ["pyproject.toml", "uv.lock", "README.md"]
EXECUTABLE = 0o100755 << 16  # zip permission bits: runnable after unzipping (macOS, Linux)
REGULAR = 0o100644 << 16


def app_files() -> list[Path]:
    files = [ROOT / f for f in APP_FILES]
    files += sorted(p for p in (ROOT / "karaoke").rglob("*")
                    if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc")
    return files


def build(out_dir: Path = ROOT / "dist", version: str | None = None) -> Path:
    """version: the release version for the file name (default: pyproject's version)."""
    version = version or tomllib.loads(
        (ROOT / "pyproject.toml").read_text("utf-8"))["project"]["version"]
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"Karaoke-{version}.zip"
    launchers = ROOT / "launchers"
    entries: list[tuple[str, bytes, int]] = [
        ("Karaoke/Karaoke.cmd", (launchers / "Karaoke.cmd").read_bytes(), REGULAR),
        ("Karaoke/Karaoke.command", (launchers / "karaoke.sh").read_bytes(), EXECUTABLE),
        ("Karaoke/karaoke.sh", (launchers / "karaoke.sh").read_bytes(), EXECUTABLE),
    ]
    entries += [(f"Karaoke/app/{p.relative_to(ROOT).as_posix()}", p.read_bytes(), REGULAR)
                for p in app_files()]
    tmp = out.with_suffix(".part")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for name, data, mode in entries:
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.external_attr = mode
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, data)
    tmp.replace(out)
    return out


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("out_dir", nargs="?", type=Path, default=ROOT / "dist")
    ap.add_argument("--version", help="release version (default: from pyproject.toml)")
    args = ap.parse_args()
    path = build(args.out_dir, args.version)
    print(f"{path} ({path.stat().st_size / 1e6:.1f} MB)")
