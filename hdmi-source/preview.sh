#!/bin/sh
set -eu
umask 077
cd "$(dirname "$0")"
export PYTHONDONTWRITEBYTECODE=1
python3 -B check.py
export HDMI_PREVIEW=1
exec python3 -B desktop.py
