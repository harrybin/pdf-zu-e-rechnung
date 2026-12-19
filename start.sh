#!/bin/sh
set -eu
cd "$(dirname "$0")"

if ! command -v uv >/dev/null 2>&1; then
    echo "uv wurde nicht gefunden. Bitte installieren und zum PATH hinzufuegen." >&2
    exit 1
fi

exec uv run --locked --python 3.13 -m e_rechnung.qt_desktop
