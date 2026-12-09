#!/bin/sh
# Installs Karaoke for this user (no admin rights): the app goes to ~/.local/share/karaoke,
# with an entry in the app menu (Karaoke, and Uninstall Karaoke), then Karaoke starts.
# Running it again installs a newer version over the old one; songs and settings in
# ~/Karaoke are kept. Remove it with "Uninstall Karaoke" in the app menu or uninstall.sh.
set -eu

src=$(cd "$(dirname "$0")" && pwd)
share="${XDG_DATA_HOME:-$HOME/.local/share}"
dest="$share/karaoke"
apps="$share/applications"

[ -f "$src/app/pyproject.toml" ] || { echo "install.sh: run it from the unpacked Karaoke folder" >&2; exit 1; }

if [ -x "$dest/karaoke.sh" ]; then             # an older version: quit it first
    "$dest/karaoke.sh" --quit || echo "install.sh: could not quit the running Karaoke; it keeps running until you quit it" >&2
fi
rm -rf "$dest.new"
mkdir -p "$dest.new" "$apps"
cp -R "$src/app" "$src/karaoke.sh" "$src/uninstall.sh" "$src/karaoke.png" "$dest.new/"
rm -rf "$dest"
mv "$dest.new" "$dest"

cat > "$apps/karaoke.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Karaoke
Comment=Make karaoke from any song and sing it on your TV
Exec="$dest/karaoke.sh"
Icon=$dest/karaoke.png
Terminal=false
Categories=AudioVideo;Audio;
StartupNotify=false
EOF
cat > "$apps/karaoke-uninstall.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Uninstall Karaoke
Exec="$dest/uninstall.sh"
Icon=$dest/karaoke.png
Terminal=true
Categories=AudioVideo;Audio;
NoDisplay=false
EOF
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$apps" || echo "install.sh: could not refresh the app menu; it updates at the next login" >&2
fi

echo "Karaoke is installed. Start it from your app menu."
if [ "${KARAOKE_NO_START:-}" != 1 ]; then
    echo "Starting Karaoke: its icon appears in the tray, and the first start downloads what it needs."
    nohup "$dest/karaoke.sh" > /dev/null 2>&1 &
fi
