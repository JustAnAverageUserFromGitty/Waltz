#!/bin/bash
# Install Waltz on a Mac (or Linux), in one go:
#   curl -fsSL https://raw.githubusercontent.com/JustAnAverageUserFromGitty/Waltz/main/install.sh | bash
# Downloads Waltz from GitHub into ~/Tunes, then starts it (start.command). Open source (MIT).
set -e
REPO="JustAnAverageUserFromGitty/Waltz"
DEST="$HOME/Tunes"
echo
echo "  ===================  INSTALL WALTZ  ==================="
echo "  Waltz goes in: $DEST"
echo
if ! command -v python3 >/dev/null || ! python3 -c "import venv" 2>/dev/null; then
  echo "  Waltz needs Python 3. On a Mac: run  xcode-select --install  (or install it from python.org),"
  echo "  then run this again."
  exit 1
fi
if [ ! -f "$DEST/server.py" ]; then
  if [ -d "$DEST" ] && [ -n "$(ls -A "$DEST")" ]; then
    echo "  There are already other files in $DEST. Rename that folder, then run this again."
    exit 1
  fi
  echo "  Downloading Waltz from GitHub..."
  tmp="$(mktemp -d)"
  curl -fsSL -o "$tmp/waltz.zip" "https://codeload.github.com/$REPO/zip/refs/heads/main"
  unzip -q "$tmp/waltz.zip" -d "$tmp"
  mkdir -p "$DEST"
  cp -R "$tmp"/*/. "$DEST"/
  rm -rf "$tmp"
  echo "  Downloaded."
else
  echo "  Waltz is already here."
fi
chmod +x "$DEST/start.command"
command -v tailscale >/dev/null || echo "  Tip: install Tailscale (tailscale.com) to use Waltz away from home."
echo "  Starting Waltz. Keep this window open (you can minimise it)."
exec "$DEST/start.command" < /dev/null
