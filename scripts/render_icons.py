"""Make every icon file of the apps from the drawings in assets/ (macOS, with Chrome).

    uv run python scripts/render_icons.py      # CHROME=/path/to/chrome to override

- assets/icon.svg: the app icon (a person singing into a microphone). The smallest sizes use
  a closer crop of it without the music notes, so the face and microphone stay readable.
- assets/menu-icon.svg: the macOS menu bar icon, a microphone and music notes in one color (macOS
  picks it).
- assets/tv-banner.html: the Android TV home-screen banner.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
STATIC = ROOT / "karaoke" / "static"
LAUNCHERS = ROOT / "launchers"
TV_RES = ROOT / "tv-app" / "app" / "src" / "main" / "res"
CHROME = os.environ.get("CHROME",
                        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")

CLOSE_UP = "translate(-17 -11) scale(1.16)"  # of the singer, in icon.svg's units
PHONE_FIT = "translate(13 22) scale(.92)"
CLOSE_UP_MAX = 32  # px: icons up to this size use the close-up
MAC_TILE = 824 / 1024  # Apple's icon grid: the tile's share of the canvas
DENSITIES = {"mdpi": 1, "hdpi": 1.5, "xhdpi": 2, "xxhdpi": 3}  # Android px per dp


def screenshot(page: Path, width: int, height: int, scale: int, out: Path) -> Image.Image:
    subprocess.run([CHROME, "--headless", "--disable-gpu", "--hide-scrollbars",
                    "--allow-file-access-from-files", "--default-background-color=00000000",
                    f"--force-device-scale-factor={scale}", f"--window-size={width},{height}",
                    f"--screenshot={out}", page.as_uri()], check=True, capture_output=True)
    image = Image.open(out).convert("RGBA")
    if image.size != (width * scale, height * scale):
        raise RuntimeError(f"{page.name} rendered at {image.size}, not "
                           f"{(width * scale, height * scale)}")
    return image


def draw(svg: str, name: str, tmp: Path) -> Image.Image:
    """The drawing, 1024 px square."""
    page = tmp / f"{name}.html"
    page.write_text("<style>body{margin:0}svg{display:block;width:512px;height:512px}</style>"
                    + svg, "utf-8")
    return screenshot(page, 512, 512, 2, tmp / f"{name}.png")


def close_up(svg: str) -> str:
    svg, notes = re.subn(r'\s*<g id="notes".*?</g>', "", svg, flags=re.S)
    svg, singer = re.subn(r'<g id="singer">', f'<g id="singer" transform="{CLOSE_UP}">', svg)
    if (notes, singer) != (1, 1):
        raise RuntimeError('icon.svg needs one <g id="notes"> and one <g id="singer">')
    return svg


def phone_foreground(svg: str) -> str:
    """The singer alone on Android's adaptive icon canvas: the phone cuts its own shape (often
    a circle) out of the middle 72 of 108 dp and draws the background itself."""
    svg = close_up(svg).replace(f' transform="{CLOSE_UP}"', f' transform="{PHONE_FIT}"')
    svg, box = re.subn(r'viewBox="0 0 256 256"', 'viewBox="-64 -64 384 384"', svg)
    svg, tile = re.subn(r' clip-path="url\(#tile\)"', "", svg)
    svg, background = re.subn(r'\s*<path fill="url\(#(bg|glow)\)"[^>]*/>', "", svg)
    if (box, tile, background) != (1, 1, 2):
        raise RuntimeError("icon.svg changed: phone_foreground() can't find its background")
    return svg


def save(image: Image.Image, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, optimize=True)
    print(f"wrote {path.relative_to(ROOT)}")


def main() -> None:
    svg = (ASSETS / "icon.svg").read_text("utf-8")
    with tempfile.TemporaryDirectory() as name:
        tmp = Path(name)
        full, close = draw(svg, "icon", tmp), draw(close_up(svg), "close-up", tmp)
        phone = draw(phone_foreground(svg), "phone", tmp)
        menu = draw((ASSETS / "menu-icon.svg").read_text("utf-8"), "menu", tmp)
        banner = screenshot(ASSETS / "tv-banner.html", 320, 180, 4, tmp / "banner.png")

        def icon(px: int) -> Image.Image:
            return (close if px <= CLOSE_UP_MAX else full).resize((px, px), Image.LANCZOS)

        # web pages, the menu icon, the Linux app
        shutil.copyfile(ASSETS / "icon.svg", STATIC / "icon.svg")
        save(icon(256), STATIC / "app-icon.png")
        save(close.resize((64, 64), Image.LANCZOS), STATIC / "tray-icon.png")  # shown at 16-32
        save(menu.resize((36, 36), Image.LANCZOS), STATIC / "tray-template.png")  # 18 pt at 2x

        # Windows
        sizes = [icon(px) for px in (256, 128, 64, 48, 32, 24, 16)]
        sizes[0].save(LAUNCHERS / "karaoke.ico", sizes=[i.size for i in sizes],
                      append_images=sizes[1:])
        print("wrote launchers/karaoke.ico")

        # macOS
        iconset = tmp / "karaoke.iconset"
        iconset.mkdir()
        for pt in (16, 32, 128, 256, 512):
            for scale, suffix in ((1, ""), (2, "@2x")):
                px = pt * scale
                tile = round(px * MAC_TILE / 2) * 2  # even, so it is centered exactly
                canvas = Image.new("RGBA", (px, px))
                art = close if pt <= CLOSE_UP_MAX else full
                canvas.paste(art.resize((tile, tile), Image.LANCZOS),
                             ((px - tile) // 2, (px - tile) // 2))
                canvas.save(iconset / f"icon_{pt}x{pt}{suffix}.png")
        subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o",
                        str(LAUNCHERS / "karaoke.icns")], check=True, capture_output=True)
        print("wrote launchers/karaoke.icns")

        # Android: TV, and phones (adaptive icon; its background is a color in the app)
        for density, scale in DENSITIES.items():
            save(icon(round(48 * scale)), TV_RES / f"mipmap-{density}" / "ic_launcher.png")
            px = round(108 * scale)
            save(phone.resize((px, px), Image.LANCZOS),
                 TV_RES / f"mipmap-{density}" / "ic_launcher_foreground.png")
            size = (round(160 * scale), round(90 * scale))
            save(banner.convert("RGB").resize(size, Image.LANCZOS),
                 TV_RES / f"drawable-{density}" / "banner.png")
        save(icon(416), TV_RES / "drawable-nodpi" / "logo.png")  # 104 dp on a 4K screen


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        sys.exit(f"render_icons.py: {Path(exc.cmd[0]).name} failed: "
                 f"{exc.stderr.decode(errors='replace').strip()[-500:]}")
    except (OSError, RuntimeError) as exc:
        sys.exit(f"render_icons.py: {exc}")
