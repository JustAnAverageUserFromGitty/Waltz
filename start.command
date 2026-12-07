#!/bin/bash
cd "$(dirname "$0")"
[ -d .venv ] || python3 -m venv .venv
source .venv/bin/activate
python -m pip install -q --upgrade pip -r requirements.txt
command -v deno >/dev/null || echo "Tip: run 'brew install deno' if YouTube downloads fail."
command -v tailscale >/dev/null && { tailscale funnel --bg 8765; tailscale funnel status; }
python server.py
