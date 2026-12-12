#!/bin/bash
# Waltz on a Mac (or Linux): double-click to start. Keep this window open (you can minimise it).
cd "$(dirname "$0")"
[ -d .venv ] || python3 -m venv .venv
source .venv/bin/activate
command -v deno >/dev/null || echo "Tip: run 'brew install deno' if YouTube downloads fail."
command -v tailscale >/dev/null && { tailscale funnel --bg 8765; tailscale funnel status; }
[ -f PASSWORD.txt ] && echo "  $(head -1 PASSWORD.txt)  (also in PASSWORD.txt)"
# The first time: once Waltz is up, open the page with a QR code to scan with the iPhone
[ -f data/.phone_page_shown ] || { (sleep 15; open "http://127.0.0.1:8765/setup" 2>/dev/null || xdg-open "http://127.0.0.1:8765/setup" 2>/dev/null; mkdir -p data; touch data/.phone_page_shown) & }
export TUNES_SERVICE=1     # updates itself from GitHub, like on Windows (this loop starts it again)
# Waltz quits to restart into a new version (and every night at 4 to update yt-dlp): start it again.
while true; do
  python -m pip install -q --upgrade pip -r requirements.txt
  if command -v caffeinate >/dev/null; then
    caffeinate -i -s python server.py      # (the Mac doesn't fall asleep while Waltz runs)
  else
    python server.py
  fi
  code=$?
  [ $code -ne 0 ] && [ $code -ne 1 ] && break    # stopped on purpose (Ctrl+C): don't start again
  echo "Restarting Waltz..."; sleep 3
done
