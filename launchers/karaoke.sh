#!/bin/sh
# Karaoke starter for macOS (double-click Karaoke.command) and Linux (run ./karaoke.sh).
#
# The first start downloads uv (a small tool that installs Python and the app's libraries)
# into ~/Karaoke/runtime, then the app itself (about 150 MB) and opens it in the browser.
# The AI components download later, the first time a song is processed. No admin rights
# are needed and nothing outside ~/Karaoke and this folder is changed.
#
# KARAOKE_DATA_DIR changes the data folder (default ~/Karaoke), KARAOKE_PORT the port (8765).
set -eu

here=$(cd "$(dirname "$0")" && pwd)
if [ -f "$here/app/pyproject.toml" ]; then
    app="$here/app"                       # the downloaded bundle
elif [ -f "$here/../pyproject.toml" ]; then
    app=$(cd "$here/.." && pwd)           # a checkout of the source code
else
    echo "Karaoke: the app folder is missing next to this file. Download Karaoke again." >&2
    exit 1
fi
data="${KARAOKE_DATA_DIR:-$HOME/Karaoke}"
port="${KARAOKE_PORT:-8765}"

if command -v uv >/dev/null 2>&1; then
    uv=$(command -v uv)                   # already installed: use it as it is set up
else
    tools="$data/runtime/uv"
    uv="$tools/uv"
    # Keep everything the app downloads under the data folder, so deleting it removes all.
    export UV_CACHE_DIR="$data/runtime/uv-cache"
    export UV_PYTHON_INSTALL_DIR="$data/runtime/python"
    if [ ! -x "$uv" ]; then
        echo "Karaoke: first start, downloading uv..."
        mkdir -p "$tools"
        if command -v curl >/dev/null 2>&1; then
            curl -LsSf https://astral.sh/uv/install.sh |
                env UV_INSTALL_DIR="$tools" UV_NO_MODIFY_PATH=1 sh
        elif command -v wget >/dev/null 2>&1; then
            wget -qO- https://astral.sh/uv/install.sh |
                env UV_INSTALL_DIR="$tools" UV_NO_MODIFY_PATH=1 sh
        else
            echo "Karaoke: curl or wget is needed to download uv." >&2
            exit 1
        fi
        if [ ! -x "$uv" ]; then
            echo "Karaoke: could not download uv. Check the internet connection and try again." >&2
            exit 1
        fi
    fi
fi

echo "Karaoke: starting on port $port (the first start downloads Python and the app)..."
echo "Karaoke: on a phone or the TV app, use this computer's address shown in the app."
exec "$uv" run --project "$app" --frozen --no-dev karaoke serve --port "$port" --open
