#!/bin/sh
# Renders the README images from the HTML sources in this folder (needs Google Chrome or Chromium).
# Usage: docs/assets/src/render.sh   — writes docs/assets/*.png at 2x.
set -e
cd "$(dirname "$0")"
CHROME="${CHROME:-/Applications/Google Chrome.app/Contents/MacOS/Google Chrome}"
render() { "$CHROME" --headless=new --disable-gpu --hide-scrollbars --force-device-scale-factor=2 \
  --window-size="$2" --screenshot="../$1.png" "file://$PWD/$1.html" >/dev/null 2>&1; }
render banner 1280,400
render social-preview 1280,640
render loop 1280,640
render modes 1280,540
render demo 1280,640
