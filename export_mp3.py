"""Save every liked and playlist song as an MP3 in the 'exports' folder,
for use outside Tunes (Apple Music, a USB stick, a car...). Needs ffmpeg."""
import json, re, shutil, sys
from pathlib import Path
import yt_dlp

BASE = Path(__file__).resolve().parent
LIB, OUT = BASE / "data" / "library.json", BASE / "exports"
if not shutil.which("ffmpeg"):
    sys.exit("ffmpeg is needed for MP3s. Install it with:  winget install Gyan.FFmpeg  then try again.")
if not LIB.exists():
    sys.exit("No library yet - like some songs in Tunes first.")
lib = json.loads(LIB.read_text("utf-8"))
tracks = {t["id"]: t for t in lib.get("liked", []) + [t for p in lib.get("playlists", []) for t in p["tracks"]]}
OUT.mkdir(exist_ok=True)
safe = lambda s: re.sub(r'[\\/:*?"<>|]', "", s).strip()[:120]
for i, t in enumerate(tracks.values(), 1):
    name = safe(f"{t['artist']} - {t['title']}")
    if (OUT / f"{name}.mp3").exists():
        continue
    print(f"[{i}/{len(tracks)}] {name}")
    opts = {"quiet": True, "no_warnings": True, "format": "bestaudio", "outtmpl": str(OUT / f"{name}.%(ext)s"),
            "writethumbnail": True,
            "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "0"},
                               {"key": "FFmpegMetadata"}, {"key": "EmbedThumbnail"}]}
    try:
        with yt_dlp.YoutubeDL(opts) as y:
            y.download([f"https://music.youtube.com/watch?v={t['id']}"])
    except Exception as e:
        print("   skipped:", str(e)[:120])
print(f"\nDone! Your MP3s are in: {OUT}")
