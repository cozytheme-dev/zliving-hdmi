#!/bin/sh
set -eu
umask 077
cd "$(dirname "$0")"
export ZL_CODE_DIR="$(pwd -P)"
export HOME="${ZL_DATA_DIR:-$ZL_CODE_DIR}"
: "${DISPLAY:?missing local X11 display}"
for n in $(seq 1 120); do
    if xrandr --current 2>/dev/null | grep -Eq '^HDMI[^ ]* connected (primary )?1920x1080[+-]'; then
        exec /usr/bin/python3 -EsB "$ZL_CODE_DIR/desktop.py"
    fi
    sleep 3
done
exit 1
