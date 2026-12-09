#!/bin/sh
# Render brand.html to the launcher banner and icon PNGs with headless Chrome.
# Usage: tv-app/art/render.sh   (CHROME=/path/to/chrome to override)
set -eu
here=$(cd "$(dirname "$0")" && pwd)
res="$here/../app/src/main/res"
chrome=${CHROME:-"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"}
[ -x "$chrome" ] || { echo "render.sh: Chrome not found at $chrome (set CHROME=...)" >&2; exit 1; }

shot() { # anchor width height scale out
  mkdir -p "$(dirname "$5")"
  "$chrome" --headless --disable-gpu --hide-scrollbars --default-background-color=00000000 \
    --force-device-scale-factor="$4" --window-size="$2,$3" \
    --screenshot="$5" "file://$here/brand.html#$1" 2>/dev/null
  [ -s "$5" ] || { echo "render.sh: failed to render $5" >&2; exit 1; }
  echo "wrote $5"
}
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
shot banner 320 180 2 "$tmp/banner@2x.png"
shot banner 320 180 0.5 "$res/drawable-mdpi/banner.png"
shot banner 320 180 0.75 "$res/drawable-hdpi/banner.png"
shot icon 96 96 0.5 "$res/mipmap-mdpi/ic_launcher.png"
shot icon 96 96 0.75 "$res/mipmap-hdpi/ic_launcher.png"
shot icon 96 96 1 "$res/mipmap-xhdpi/ic_launcher.png"
shot icon 96 96 1.5 "$res/mipmap-xxhdpi/ic_launcher.png"
shot banner 320 180 1.5 "$res/drawable-xxhdpi/banner.png"
# xhdpi banner is 320x180 px; render at 2x and scale down for smoother edges.
sips -z 180 320 "$tmp/banner@2x.png" --out "$res/drawable-xhdpi/banner.png" >/dev/null \
  || { echo "render.sh: could not scale the banner" >&2; exit 1; }
echo "wrote $res/drawable-xhdpi/banner.png"
