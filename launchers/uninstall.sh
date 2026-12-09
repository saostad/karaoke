#!/bin/sh
# Uninstalls Karaoke for this user: quits it, removes the app, its app menu entries and
# starting at login. Songs, settings and the downloaded components stay in ~/Karaoke (the
# last step offers to delete the downloaded components; delete ~/Karaoke to remove songs).
# --yes: don't ask.
set -eu

here=$(cd "$(dirname "$0")" && pwd)
share="${XDG_DATA_HOME:-$HOME/.local/share}"
dest="$share/karaoke"
apps="$share/applications"
data="${KARAOKE_DATA_DIR:-$HOME/Karaoke}"
yes=0
[ "${1:-}" = "--yes" ] && yes=1

ask() { # question, answer when nobody can be asked (yes|no) -> 0 for yes
    [ "$yes" = 1 ] && return 0
    if [ -t 0 ]; then
        printf '%s [y/N] ' "$1"
        read -r answer
        case "$answer" in [yY]*) return 0 ;; *) return 1 ;; esac
    elif command -v zenity >/dev/null 2>&1; then
        zenity --question --title "Uninstall Karaoke" --text "$1"
    else
        [ "$2" = yes ]
    fi
}

# Without a terminal or zenity, choosing "Uninstall Karaoke" was the answer.
ask "Uninstall Karaoke? Your songs and settings in $data are kept." yes || { echo "Cancelled."; exit 0; }

if [ -x "$here/karaoke.sh" ]; then
    "$here/karaoke.sh" --quit || echo "uninstall.sh: could not quit Karaoke; close it from its tray icon" >&2
fi
rm -f "${XDG_CONFIG_HOME:-$HOME/.config}/autostart/karaoke.desktop"
rm -f "$apps/karaoke.desktop" "$apps/karaoke-uninstall.desktop"
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$apps" || echo "uninstall.sh: could not refresh the app menu" >&2
fi
case "$here" in
    "$dest") rm -rf "$dest" ;;
    *) echo "uninstall.sh: not removing $here (not the installed copy)" ;;
esac
echo "Karaoke is uninstalled."

if [ -d "$data/runtime" ] && ask "Also delete the downloaded components (Python, AI libraries) in $data/runtime? Songs are kept." no; then
    rm -rf "$data/runtime"
    echo "Deleted $data/runtime."
fi
