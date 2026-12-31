#!/bin/sh
set -eu
: "${ZL_CHROME:?missing browser}" "${PULSE_SERVER:?missing audio server}" "${PULSE_SINK:?missing HDMI sink}"
if [ "${TV_BUS:-}" != 1 ]; then
    exec env TV_BUS=1 dbus-run-session -- /bin/sh "$0" "$@"
fi
code="${ZL_CODE_DIR:-$HOME}"
cd "$code"
page="file://${ZL_RUNTIME_DIR:-$code}/index.html"
export ACCESSIBILITY_ENABLED=1 GTK_MODULES=gail:atk-bridge
chrome="$ZL_CHROME"
export LANGUAGE=zh_CN:zh LANG=C.UTF-8 LC_ALL=C.UTF-8
entry=${1:-$page}
# Chrome shares process flags within a profile. Keep public browsing separate.
case "${ZL_PROFILE_LAYOUT:-}" in
    "") prefix="" ;;
    isolated-v1) prefix=zliving- ;;
    *) exit 1 ;;
esac
export ZL_PORTAL_PROFILE="$HOME/${prefix}profile"
set -- "$chrome"
case "$entry" in
    --app=http://127.0.0.1:20123/home/video/index)
        profile="$HOME/${prefix}video-profile"
        if [ "${ZL_PLAYER:-0}" = 1 ]; then
            set -- /usr/bin/python3 -IB "$code/library.py" "$chrome"
        fi ;;
    "${ZL_PORTAL:-}"/apphome_music/music/home|"${ZL_PORTAL:-}"/apphome_photoAlbum/album/photo)
        [ -n "${ZL_PORTAL:-}" ] || exit 1
        profile="$ZL_PORTAL_PROFILE" ;;
    "$page"|chrome://newtab/) profile="$HOME/${prefix}web-profile" ;;
    *) exit 1 ;;
esac
for dir in "$profile" "$ZL_PORTAL_PROFILE"; do
    [ ! -L "$dir" ] && { [ ! -e "$dir" ] || [ -d "$dir" ]; } || exit 1
done
/usr/bin/python3 -EsB keyboard.py "$entry" &
keyboard=$!
trap 'kill "$keyboard" 2>/dev/null || :' EXIT
"$@" --lang=zh-CN --accept-lang=zh-CN,zh --force-renderer-accessibility \
          --force-device-scale-factor=1.25 \
          --user-data-dir="$profile" --disk-cache-size=134217728 \
          --ozone-platform=x11 --no-first-run --no-default-browser-check \
          --disable-sync --start-maximized \
          --homepage="$page" "$entry"
