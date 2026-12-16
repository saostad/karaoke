#!/bin/sh
# Karaoke launcher for macOS (it is Karaoke.app/Contents/MacOS/Karaoke) and Linux (karaoke.sh,
# started from the app menu once install.sh has run).
#
# The first start downloads uv (a small tool that installs Python and libraries) into
# ~/Karaoke/runtime, then Python and the app's libraries (about 130 MB) into
# ~/Karaoke/runtime/app-env. Then it starts the Karaoke menu (`python -m karaoke tray`): an
# icon in the menu bar (macOS) or tray (Linux) to start, stop and configure the server. The
# AI components download later, the first time a song is processed. Nothing outside
# ~/Karaoke and the app's folder is changed, and no admin rights are needed.
#
# Arguments are passed on: --background (started at login), --quit (quit a running Karaoke).
# KARAOKE_DATA_DIR changes the data folder (default ~/Karaoke), KARAOKE_PORT the port (8765).
set -eu

# Apple silicon: if this still runs under Rosetta (Intel), run it natively instead, or Intel
# builds of uv and Python would be downloaded (no AI libraries exist for those).
if [ "$(sysctl -n sysctl.proc_translated 2>/dev/null || echo 0)" = 1 ]; then
    exec /usr/bin/arch -arm64 /bin/sh "$0" "$@"
fi

here=$(cd "$(dirname "$0")" && pwd)
self="$here/$(basename "$0")"
data="${KARAOKE_DATA_DIR:-$HOME/Karaoke}"
runtime="$data/runtime"
log="$data/logs/launcher.log"
if [ "${1:-}" = --quit ] && [ ! -x "$runtime/app-env/bin/python" ]; then
    echo "Karaoke is not running."                 # never started on this account
    exit 0
fi
mkdir -p "$runtime" "$data/logs"
echo "Karaoke launcher on $(uname -sm)" > "$log"

# Messages: printed in a terminal; shown as a notification or a message box when started
# from the Finder, the Dock or the app menu.
notice() {
    echo "Karaoke: $1"
    [ -t 1 ] && return
    if command -v osascript >/dev/null 2>&1; then
        osascript -e "display notification \"$1\" with title \"Karaoke\"" >/dev/null 2>&1 \
            || echo "Karaoke: could not show a notification" >> "$log"
    elif command -v notify-send >/dev/null 2>&1; then
        notify-send Karaoke "$1" || echo "Karaoke: could not show a notification" >> "$log"
    fi
}
fail() {
    echo "Karaoke: $1" >&2
    echo "ERROR: $1" >> "$log"
    if [ ! -t 2 ]; then
        if command -v osascript >/dev/null 2>&1; then
            osascript -e "display alert \"Karaoke couldn't start\" message \"$1\" as critical" \
                >/dev/null 2>&1 || true
        elif command -v zenity >/dev/null 2>&1; then
            zenity --error --title "Karaoke couldn't start" --text "$1" || true
        elif command -v notify-send >/dev/null 2>&1; then
            notify-send "Karaoke couldn't start" "$1" || true
        fi
    fi
    exit 1
}

if [ -f "$here/../Resources/app/pyproject.toml" ]; then
    app=$(cd "$here/../Resources/app" && pwd)  # Karaoke.app
elif [ -f "$here/app/pyproject.toml" ]; then
    app="$here/app"                            # installed (Linux) or unpacked
elif [ -f "$here/../pyproject.toml" ]; then
    app=$(cd "$here/.." && pwd)                # a checkout of the source code
else
    fail "The app's files are missing. Download and install Karaoke again."
fi

uv=$(command -v uv || true)
# macOS login agents don't read shell profiles. Look for an existing user or
# Homebrew installation before attempting a download during network startup.
# Keep using Karaoke's private Python and cache if it already bootstrapped uv.
if [ -z "$uv" ] && [ ! -x "$runtime/uv/uv" ] && [ "$(uname -s)" = Darwin ]; then
    for candidate in "$HOME/.local/bin/uv" /opt/homebrew/bin/uv /usr/local/bin/uv; do
        if [ -x "$candidate" ] && [ -f "$candidate" ]; then
            uv="$candidate"
            break
        fi
    done
fi
if [ -z "$uv" ]; then
    uv="$runtime/uv/uv"
    # Keep everything the app downloads under the data folder, so deleting it removes all.
    export UV_CACHE_DIR="$runtime/uv-cache"
    export UV_PYTHON_INSTALL_DIR="$runtime/python"
    if [ ! -x "$uv" ]; then
        notice "Setting up Karaoke: downloading what it needs (about 130 MB). This happens once."
        mkdir -p "$runtime/uv"
        if command -v curl >/dev/null 2>&1; then
            curl -LsSf https://astral.sh/uv/install.sh 2>> "$log" |
                env UV_INSTALL_DIR="$runtime/uv" UV_NO_MODIFY_PATH=1 sh >> "$log" 2>&1 || true
        elif command -v wget >/dev/null 2>&1; then
            wget -qO- https://astral.sh/uv/install.sh |
                env UV_INSTALL_DIR="$runtime/uv" UV_NO_MODIFY_PATH=1 sh >> "$log" 2>&1 || true
        else
            fail "curl or wget is needed to download Karaoke's components."
        fi
        [ -x "$uv" ] || fail "Couldn't download Karaoke's components. Check the internet connection and try again. Details: $log"
    fi
fi
echo "Using uv at $uv" >> "$log"

# The app's Python environment lives in the data folder, so the app's own folder can stay
# read-only (macOS runs a downloaded app from a read-only copy until it is moved).
export UV_PROJECT_ENVIRONMENT="$runtime/app-env"
# uv's own Python, not one installed on the computer: updating or removing that one (with
# Homebrew, say) would break the app. The user can still choose with UV_NO_MANAGED_PYTHON.
[ -n "${UV_NO_MANAGED_PYTHON:-}" ] || export UV_MANAGED_PYTHON=1
export PYTHONPATH="$app"
export PYTHONPYCACHEPREFIX="$runtime/pycache"
export KARAOKE_LAUNCHER="$self"
export UV="$uv"                                # the app installs the AI components with it

case " $* " in
    *" --quit "*) ;;                           # quitting: no need to update anything
    *)
        [ -d "$UV_PROJECT_ENVIRONMENT" ] || notice "Setting up Karaoke: downloading Python and the app's libraries (about 130 MB). This happens once."
        if [ -t 1 ]; then                      # progress shows in the terminal
            "$uv" sync --project "$app" --frozen --no-dev --no-install-project \
                || fail "Couldn't download the app's libraries. Check the internet connection and try again (details above)."
        else
            "$uv" sync --project "$app" --frozen --no-dev --no-install-project >> "$log" 2>&1 \
                || fail "Couldn't download the app's libraries. Check the internet connection and try again. Details: $log"
        fi
        ;;
esac
[ -x "$UV_PROJECT_ENVIRONMENT/bin/python" ] || fail "Karaoke's Python environment is missing. Details: $log"

py="$UV_PROJECT_ENVIRONMENT/bin/python"
if [ "$(uname -s)" != Darwin ] || [ "${1:-}" = --quit ]; then
    exec "$py" -m karaoke tray "$@"
fi
# macOS: Karaoke.app starts the menu as a process of its own and exits (if the app itself
# became Python, macOS would not show its menu bar icon). Wait until the menu runs, so a
# failure to start is shown rather than lost.
nohup "$py" -m karaoke tray "$@" >> "$log" 2>&1 &
pid=$!
tries=0
while [ "$tries" -lt 150 ]; do                 # up to 30 s
    [ -f "$runtime/karaoke.ipc" ] && exit 0    # the menu is up
    if ! kill -0 "$pid" 2>/dev/null; then      # it ended: already running elsewhere, or failed
        wait "$pid" && exit 0
        fail "Karaoke stopped while starting. Details: $log"
    fi
    sleep 0.2
    tries=$((tries + 1))
done
