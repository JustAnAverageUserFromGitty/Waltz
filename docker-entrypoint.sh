#!/bin/sh
# YouTube changes often, so get the newest yt-dlp each time the container starts
# (Waltz restarts by itself every night at 4, so this happens daily).
pip install -q --no-cache-dir -U "yt-dlp[default]" bgutil-ytdlp-pot-provider \
  || echo "(couldn't update yt-dlp: using the one in the image)"
exec python server.py
