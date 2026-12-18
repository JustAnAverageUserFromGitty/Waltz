"""Waltz — your personal, ad-free music server.

The iPhone app only asks for songs. This PC does the work: searches
YouTube Music, downloads with yt-dlp, and sends the finished files back.
"""
import os
# The number crunching (notes, scores, beats) may use 2 of the PC's cores, not all of them, so
# streaming to your phone always has room. (Set before numpy is first loaded.)
for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "2")
import getpass
import gzip
import hashlib
import hmac
import io
import collections
import json
import math
import re
import secrets
import subprocess
import sys
import threading
import time
import unicodedata
import queue
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from flask import Flask, Response, abort, jsonify, request, send_file, send_from_directory, make_response, stream_with_context
import requests
import yt_dlp
from ytmusicapi import YTMusic
from PIL import Image

BASE = Path(__file__).resolve().parent
STATIC = BASE / "static"
DATA = BASE / "data"
CACHE = DATA / "cache"
# Everything Waltz keeps stays in its own folder: yt-dlp's cache (YouTube's player code) and
# temporary files too, instead of the user's (or, for the background service, Windows') folders.
os.environ.setdefault("XDG_CACHE_HOME", str(DATA / "yt-dlp-cache"))
IMGS = DATA / "images"
LYRICS = DATA / "lyrics"
LIB = DATA / "library.json"
CONFIG = DATA / "config.json"
PORT = int(os.environ.get("PORT", 8765))
HOST = os.environ.get("WALTZ_HOST", "127.0.0.1")   # Docker: 0.0.0.0 (the container's own network)
CACHE_GB = float(os.environ.get("CACHE_GB", 0.3))   # songs kept on the PC: 300 MB at most (about 100 songs)
KEEP_DAYS = float(os.environ.get("WALTZ_KEEP_DAYS", 14))   # pictures, lyrics, beats and sheet music unused this long go
ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


def fold(s):
    """Text for comparing names, in every alphabet: lower case, letters and digits only (anything else
    becomes a space), and no accents on Latin, Greek or Cyrillic letters ("Beyoncé" -> "beyonce",
    "Тёмная" -> "темная"). "Два солдата", "米津玄師" and "아이유" keep their letters: comparing only a-z
    made every such name empty, so all of them counted as the same song or artist."""
    out, base = [], ""
    for ch in unicodedata.normalize("NFKD", (s or "").casefold()):
        cat = unicodedata.category(ch)
        if cat[0] == "M":                  # a mark on the letter before it
            if base and ord(base) >= 0x530:  # (in Japanese, Hindi, Thai... it's part of the letter: keep)
                out.append(ch)
            continue
        base = ch
        out.append(ch if cat[0] in "LN" else " ")
    return unicodedata.normalize("NFC", "".join(out))
FORMATS = {  # what the phone asks for -> (yt-dlp format, file ext, mime)
    # A plain file first (protocol https): it can be fetched in pieces and played while it
    # arrives. Only if there's none, YouTube's streaming playlist (HLS), which has to be fully
    # downloaded by yt-dlp before it can play.
    "opus": ("bestaudio[acodec=opus][ext=webm][protocol=https]/bestaudio[acodec=opus][protocol=https]/"
             "bestaudio[acodec=opus][ext=webm]/bestaudio[acodec=opus]", "webm", "audio/webm"),
    "aac": ("bestaudio[ext=m4a][protocol=https]/bestaudio[acodec^=mp4a][protocol=https]/"
            "bestaudio[ext=m4a]/bestaudio[acodec^=mp4a]", "m4a", "audio/mp4"),
}
OFFICIAL = {"MUSIC_VIDEO_TYPE_ATV", "MUSIC_VIDEO_TYPE_OMV"}  # songs + official videos only

for d in (CACHE, IMGS, LYRICS):
    d.mkdir(parents=True, exist_ok=True)
app = Flask(__name__, static_folder=None)
yt = YTMusic()
locks: dict[str, threading.Lock] = {}
locks_guard = threading.Lock()
lib_lock = threading.Lock()


def lock_for(key):
    with locks_guard:
        return locks.setdefault(key, threading.Lock())


# ======================= password & login =======================
def load_config():
    if CONFIG.exists():
        return json.loads(CONFIG.read_text("utf-8"))
    return {}


def hash_pw(pw, salt):
    return hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex()


def set_password():
    print("\n  Choose a password for Waltz (you'll type it once on your iPhone).")
    print("  Make it long, e.g. 3-4 random words.\n")
    while True:
        pw = getpass.getpass("  New password: ")
        if len(pw) < 8:
            print("  Too short - use at least 8 characters.")
            continue
        if getpass.getpass("  Type it again: ") != pw:
            print("  Didn't match, try again.")
            continue
        break
    salt = secrets.token_hex(16)
    # a new secret logs out every device that was signed in before
    cfg = {"salt": salt, "hash": hash_pw(pw, salt), "secret": secrets.token_hex(32)}
    CONFIG.write_text(json.dumps(cfg), "utf-8")
    PW_TXT.write_text(f"Your Waltz password:  {pw}\n\nTo change it, run reset_password.bat.\n", "utf-8")
    print("  Password saved.\n")
    return cfg


PW_TXT = Path(os.environ.get("WALTZ_PASSWORD_FILE") or BASE / "PASSWORD.txt")  # so you can always look it up


def make_password():
    """First run: invent a strong, easy-to-type password instead of asking."""
    words = ("apple bass beach bird blue cake cloud coral drum echo fern fox gold jazz "
             "lemon maple mango moon neon ocean olive owl piano pine river rocket sky "
             "snow soul star storm sun tiger tulip violet wave wolf").split()
    pw = "-".join(secrets.choice(words) for _ in range(4)) + "-" + str(secrets.randbelow(90) + 10)
    salt = secrets.token_hex(16)
    cfg = {"salt": salt, "hash": hash_pw(pw, salt), "secret": secrets.token_hex(32)}
    CONFIG.write_text(json.dumps(cfg), "utf-8")
    PW_TXT.write_text(f"Your Waltz password:  {pw}\n\nTo change it, run reset_password.bat.\n", "utf-8")
    return cfg


CFG = load_config()
TOKEN = ""
fails: dict[str, list[float]] = {}
LOCK_AFTER, LOCK_SECONDS = 5, 15 * 60


def client_key():
    fwd = request.headers.get("X-Forwarded-For", "")
    return fwd.split(",")[0].strip() or request.remote_addr or "?"


def locked_out(key):
    now = time.time()
    for k in list(fails):  # forget wrong tries older than 15 minutes, for everyone
        fails[k] = [t for t in fails[k] if now - t < LOCK_SECONDS]
        if not fails[k]:
            del fails[k]
    everyone = sum(len(v) for v in fails.values())
    return len(fails.get(key, [])) >= LOCK_AFTER or everyone >= 30


@app.post("/api/login")
def login():
    key = client_key()
    if locked_out(key):
        return jsonify(error="Too many wrong tries. Wait 15 minutes."), 429
    pw = (request.get_json(silent=True) or {}).get("password", "")
    if not hmac.compare_digest(hash_pw(pw, CFG["salt"]), CFG["hash"]):
        fails.setdefault(key, []).append(time.time())
        time.sleep(1)
        return jsonify(error="Wrong password"), 401
    fails.pop(key, None)
    resp = make_response(jsonify(ok=True))
    resp.set_cookie("tunes", TOKEN, max_age=60 * 60 * 24 * 365, httponly=True,
                    secure=request.headers.get("X-Forwarded-Proto") == "https" or request.is_secure,
                    samesite="Lax")
    return resp


@app.before_request
def foreground_request():
    _tl.bg = False                       # (a request thread may have served a background one before)
    _tl.hurry = False                    # (set by a song asked for to play right now, see fix_m4a)


@app.before_request
def require_login():
    p = request.path
    if not p.startswith("/api/") or p in ("/api/login", "/api/ping", "/api/control/restart", "/api/control/update"):
        return
    if not hmac.compare_digest(request.cookies.get("tunes", ""), TOKEN):
        return jsonify(error="login"), 401


# Grilled cheese mode (see the player page): on for every device until you restart Waltz yourself
# (Waltz Control, Restart). Updates, the nightly restart and the PC's own restarts don't end it.
RESTART_FILE, CHEESE_FILE = DATA / "restart_id.txt", DATA / "cheese.json"
if not RESTART_FILE.exists():
    RESTART_FILE.write_text(secrets.token_hex(8), "utf-8")
RESTART_ID = RESTART_FILE.read_text("utf-8").strip()


def cheese_now():
    try:
        c = json.loads(CHEESE_FILE.read_text("utf-8"))
        return c if c.get("restart") == RESTART_ID and c.get("id") else None
    except (OSError, ValueError):
        return None


@app.get("/api/ping")
def ping():
    authed = hmac.compare_digest(request.cookies.get("tunes", ""), TOKEN)
    c = cheese_now() if authed else None
    return jsonify(ok=True, authed=authed, cheese=c and {k: c.get(k, "") for k in ("id", "title", "artist", "art")})


@app.post("/api/cheese")
def cheese_on():
    d = request.get_json(silent=True) or {}
    vid = str(d.get("id") or "")
    if not ID_RE.match(vid):
        abort(400)
    if not cheese_now():
        text = lambda v: str(v or "")[:300]
        CHEESE_FILE.write_text(json.dumps({"id": vid, "title": text(d.get("title")), "artist": text(d.get("artist")),
                                           "art": text(d.get("art")), "restart": RESTART_ID}), "utf-8")
    return jsonify(ok=True)


# ======================= library backup =======================
# Every device keeps its own copy and sends its changes here. Each saved version gets a
# number ("rev"). A device says which version its changes started from, so the PC can merge
# them with what other devices changed in the meantime, instead of one overwriting the other.
LIB_HIST = DATA / "libhist"
LIB_HIST.mkdir(exist_ok=True)


def lib_read():
    try:
        d = json.loads(LIB.read_text("utf-8"))
    except Exception:
        d = {}
    rev = d.pop("_rev", 0) if isinstance(d, dict) else 0
    return rev, d if isinstance(d, dict) else {}


def lib_write(rev, d):
    tmp = LIB.with_suffix(".tmp")
    tmp.write_text(json.dumps({**d, "_rev": rev}, ensure_ascii=False), "utf-8")
    os.replace(tmp, LIB)
    (LIB_HIST / f"{rev}.json").write_text(json.dumps(d, ensure_ascii=False), "utf-8")
    for old_file in sorted(LIB_HIST.glob("*.json"), key=lambda f: int(f.stem))[:-80]:
        old_file.unlink(missing_ok=True)


def lib_at(rev):
    try:
        return json.loads((LIB_HIST / f"{int(rev)}.json").read_text("utf-8"))
    except Exception:
        return None


def _ids(ts):
    return [t.get("id") for t in ts]


def _reordered(b, x):
    """Did this side change the order of the songs that were already there?"""
    bset = set(_ids(b))
    kept = [i for i in _ids(x) if i in bset]
    keep = set(kept)
    return kept != [i for i in _ids(b) if i in keep]


def merge_tracks(b, s, l, newest_first):
    """Three-way merge of a song list: keeps both sides' additions, removals and reordering."""
    s, l = s or [], l or []
    if b is not None:
        if _ids(l) == _ids(b):
            return s
        if _ids(s) == _ids(b):
            return l
        bset = set(_ids(b))
    else:
        bset = set()
    removed = (bset - set(_ids(l))) | (bset - set(_ids(s)))
    # the side that reordered decides the order; the other side's new songs are added to it
    first, second = (s, l) if b is not None and _reordered(b, s) and not _reordered(b, l) else (l, s)
    out = [t for t in first if t.get("id") not in removed]
    have = set(_ids(out))
    extra = [t for t in second if t.get("id") not in removed and t.get("id") not in have]
    return extra + out if newest_first else out + extra


def merge_playlists(b, s, l):
    bm = {p.get("id"): p for p in b} if b is not None else {}
    sm = {p.get("id"): p for p in s or []}
    lm = {p.get("id"): p for p in l or []}
    order = [p.get("id") for p in l or []] + [p.get("id") for p in s or [] if p.get("id") not in lm]
    out = []
    for pid in order:
        sp, lp, bp = sm.get(pid), lm.get(pid), bm.get(pid)
        if sp and lp:
            name = lp.get("name") if bp is None or lp.get("name") != bp.get("name") else sp.get("name")
            out.append({**sp, **lp, "name": name,
                        "tracks": merge_tracks(bp.get("tracks") if bp else None, sp.get("tracks"), lp.get("tracks"), False)})
        elif lp:      # only this device has it: new here, or deleted elsewhere
            if bp is not None and lp == bp:
                continue
            out.append(lp)
        elif sp:      # only the PC has it: new elsewhere, or deleted on this device
            if bp is not None and sp == bp:
                continue
            out.append(sp)
    return out


HISTORY = 300   # songs kept in your listening history
PLAY_LOG = 3000  # plays remembered with their time (for "On repeat")


def merge_lib(b, s, l):
    out = {**s, **l}
    out["liked"] = merge_tracks(b.get("liked") if b is not None else None, s.get("liked"), l.get("liked"), True)
    out["playlists"] = merge_playlists(b.get("playlists") if b is not None else None, s.get("playlists"), l.get("playlists"))
    lp = {**(s.get("lastPlayed") or {})}
    for k, v in (l.get("lastPlayed") or {}).items():
        lp[k] = max(v or 0, lp.get(k) or 0)
    out["lastPlayed"] = lp
    plays, bp = {**(s.get("plays") or {})}, (b or {}).get("plays") or {}
    for k, v in (l.get("plays") or {}).items():
        plays[k] = max(plays.get(k, 0) + v - bp.get(k, 0), v, plays.get(k, 0)) if b is not None else max(v, plays.get(k, 0))
    out["plays"] = plays
    # when songs were played (for "On repeat") and added (for "Recently added"), from every device
    log = {(e[0], e[1]) for e in (s.get("log") or []) + (l.get("log") or []) if isinstance(e, list) and len(e) == 2}
    out["log"] = [list(e) for e in sorted(log, key=lambda e: e[1])][-PLAY_LOG:]
    added = {**(s.get("added") or {})}
    for k, v in (l.get("added") or {}).items():
        added[k] = max(v or 0, added.get(k) or 0)
    out["added"] = added
    # songs skipped early ([times, when]), from every device: the newest word on each song wins
    skips = {k: v for k, v in (s.get("skips") or {}).items() if isinstance(v, list) and len(v) == 2}
    for k, v in (l.get("skips") or {}).items():
        if isinstance(v, list) and len(v) == 2 and (k not in skips or (v[1] or 0) >= (skips[k][1] or 0)):
            skips[k] = v
    for k in set((s.get("skips") or {})) - set(l.get("skips") or {}):   # forgiven on this device since
        if b is not None and k in ((b or {}).get("skips") or {}) and k in skips and skips[k] == (b.get("skips") or {}).get(k):
            skips.pop(k)
    out["skips"] = dict(sorted(skips.items(), key=lambda kv: -(kv[1][1] or 0))[:500])
    # listening history: songs removed from it (or a cleared history) stay gone on every device,
    # unless the song is played again later
    # (the device that changed it last wins, so an Undo sticks too)
    src = l if (l.get("histEdit") or 0) >= (s.get("histEdit") or 0) else s
    cleared, off = src.get("histCleared") or 0, src.get("histOff") or {}
    out["histCleared"], out["histOff"], out["histEdit"] = cleared, off, src.get("histEdit") or 0
    seen, rec = set(), []
    for t in sorted((l.get("recent") or []) + (s.get("recent") or []), key=lambda t: -(lp.get(t.get("id")) or 0)):
        i = t.get("id")
        if i not in seen and (lp.get(i) or 0) > max(cleared, off.get(i) or 0):
            seen.add(i); rec.append(t)
    out["recent"] = rec[:HISTORY]
    return out


# Daily backups: the first change each day saves the library as it was, so a mistake (or a
# broken phone) never costs more than that day. Kept: the last 30 days, then one a month for a year.
BACKUPS = DATA / "backups"
BACKUP_RE = re.compile(r"\d{4}-\d{2}-\d{2}(\.\d{4})?$")


def backup(d, name=None):
    if not (d.get("liked") or d.get("playlists")):
        return
    BACKUPS.mkdir(exist_ok=True)
    f = BACKUPS / f"{name or time.strftime('%Y-%m-%d')}.json"
    if f.exists() and not name:
        return
    f.write_text(json.dumps({k: d.get(k) for k in ("liked", "playlists")}, ensure_ascii=False), "utf-8")
    days = sorted((x for x in BACKUPS.glob("*.json") if BACKUP_RE.match(x.stem)), key=lambda x: x.stem, reverse=True)
    keep, months = set(days[:30]), set()
    for x in reversed(days[30:]):                      # older ones: the first of each month, for a year
        m = x.stem[:7]
        if m not in months and x.stem >= time.strftime("%Y-%m", time.localtime(time.time() - 366 * 86400)):
            months.add(m); keep.add(x)
    for x in days:
        if x not in keep:
            x.unlink(missing_ok=True)


def backup_list():
    out = []
    for f in sorted(BACKUPS.glob("*.json"), key=lambda x: x.stem, reverse=True) if BACKUPS.exists() else []:
        if not BACKUP_RE.match(f.stem):
            continue
        try:
            d = json.loads(f.read_text("utf-8"))
        except ValueError:
            continue
        pls = d.get("playlists") or []
        out.append({"name": f.stem, "liked": len(d.get("liked") or []), "playlists": len(pls),
                    "songs": sum(len(p.get("tracks") or []) for p in pls)})
    return out


@app.get("/api/backups")
def backups():
    return jsonify(backup_list())


@app.get("/api/backups/<name>")
def backup_get(name):
    if not BACKUP_RE.match(name) or not (BACKUPS / f"{name}.json").exists():
        abort(404)
    return jsonify(json.loads((BACKUPS / f"{name}.json").read_text("utf-8")))


@app.post("/api/backups/<name>/restore")
def backup_restore(name):
    """Bring back one playlist from a backup ({"playlist": id}), or your liked songs and all your
    playlists as they were ({"all": true}). Your history and plays stay as they are."""
    if not BACKUP_RE.match(name) or not (BACKUPS / f"{name}.json").exists():
        abort(404)
    b = json.loads((BACKUPS / f"{name}.json").read_text("utf-8"))
    body = request.get_json(silent=True) or {}
    with lib_lock:
        rev, cur = lib_read()
        if body.get("all"):
            backup(cur, time.strftime("%Y-%m-%d.%H%M"))     # (so the restore itself can be undone)
            new = {**cur, "liked": b.get("liked") or [], "playlists": b.get("playlists") or []}
        else:
            pl = next((x for x in b.get("playlists") or [] if x.get("id") == body.get("playlist")), None)
            if not pl:
                abort(404)
            pls = [x for x in cur.get("playlists") or [] if x.get("id") != pl.get("id")]
            at = next((i for i, x in enumerate(cur.get("playlists") or []) if x.get("id") == pl.get("id")), len(pls))
            new = {**cur, "playlists": pls[:at] + [pl] + pls[at:]}
        rev += 1
        lib_write(rev, new)
    return jsonify(rev=rev, lib=new)


@app.get("/api/library")
def get_library():
    with lib_lock:
        rev, d = lib_read()
    if request.args.get("since") == str(rev):
        return jsonify(rev=rev, same=True)
    return jsonify(rev=rev, lib=d)


@app.put("/api/library")
def put_library():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        abort(400)
    if "lib" in body:
        local, base = body.get("lib"), body.get("base")
    else:                      # an older copy of the app sends just the library
        local, base = body, None
    if not isinstance(local, dict):
        abort(400)
    with lib_lock:
        rev, server = lib_read()
        try:
            base = int(base) if base is not None else None
        except (TypeError, ValueError):
            base = None
        if base is not None and base == rev:
            merged = local                                   # nothing changed elsewhere
        else:
            merged = merge_lib(lib_at(base) if base is not None else None, server, local)
        if merged != server or not (LIB_HIST / f"{rev}.json").exists():
            if merged != server:
                backup(server)                               # (the day's first change: how it was before)
            rev += 1
            lib_write(rev, merged)
        try:
            diary_add(merged)                                # (every play, kept for Wrapped)
        except Exception as e:
            log(f"couldn't write down plays for Wrapped: {e}")
    return jsonify(rev=rev, lib=merged)


# ======================= YouTube Music =======================
def big_art(thumbs):
    if not thumbs:
        return ""
    url = max(thumbs, key=lambda t: t.get("width", 0)).get("url", "")
    return re.sub(r"=w\d+-h\d+", "=w544-h544", url)


def secs(length):
    try:
        parts = [int(x) for x in (length or "").split(":")]
        s = 0
        for x in parts:
            s = s * 60 + x
        return s
    except ValueError:
        return 0


def norm(t, video_id=None):
    artists = ", ".join(a["name"] for a in (t.get("artists") or []) if a.get("name"))
    if t.get("videoId") and t.get("title"):
        if len(META) > 5000:
            META.clear()
        META[t["videoId"]] = (t["title"], artists.split(",")[0])
    album = (t.get("album") or {}).get("name", "") if isinstance(t.get("album"), dict) else ""
    vid = t.get("counterpart", {}).get("videoId") if t.get("counterpart") else None
    return {"id": video_id or t["videoId"], "title": t.get("title") or "Unknown",
            "artist": artists, "album": album,
            "duration": t.get("duration_seconds") or secs(t.get("length")),
            "art": big_art(t.get("thumbnails") or t.get("thumbnail")),
            "video": vid, "views": count(t.get("views"))}


def count(text):
    """YouTube's play/view count ("1.2B", "345M", "12K", "4,505") as a number; 0 when unknown."""
    m = re.match(r"([\d.,]+)\s*([KMB]?)", (text or "").strip(), re.I)
    if not m:
        return 0
    try:
        n = float(m.group(1).replace(",", ""))
    except ValueError:
        return 0
    return int(n * {"": 1, "K": 1e3, "M": 1e6, "B": 1e9}[m.group(2).upper()])


JUNK = re.compile(r"\s*[\(\[][^\)\]]*\b(official|audio|video|lyrics?|visuali[sz]er|music video|hd|hq|4k)\b[^\)\]]*[\)\]]", re.I)


def simple(title):
    return re.sub(r"\s+", "", fold(JUNK.sub("", title or "")))


LYRIC = re.compile(r"\s*[\(\[][^\)\]]*\blyrics?\b[^\)\]]*[\)\]]|\s*[-|]\s*lyrics?\s*$", re.I)


def core(title):
    """Just the song's name: no (feat. ...), [Remastered], - Radio Edit and so on."""
    t = re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", title or "")
    t = re.sub(r"\s+(feat\.?|ft\.?|featuring|with)\s.*$", "", t, flags=re.I)
    return simple(t)


def search_web(q, n=15):
    """Regular YouTube's search (what the YouTube app shows), as YouTube Music results. YouTube Music
    leaves age-restricted videos out of its search when not signed in, so for a song like Nirvana's
    "Come As You Are" neither the official video nor any lyric video showed up. (Not signed in: a
    search isn't a song lookup, so it doesn't count toward the account's limit.)"""
    opts = {"quiet": True, "no_warnings": True, "extract_flat": True, "skip_download": True, "socket_timeout": 8}
    with yt_dlp.YoutubeDL(opts) as y:
        info = y.extract_info(f"ytsearch{n}:{q}", download=False)
    out = []
    for e in (info or {}).get("entries") or []:
        vid = (e or {}).get("id") or ""
        if not ID_RE.match(vid) or e.get("live_status") in ("is_live", "is_upcoming") or "/shorts/" in (e.get("url") or ""):
            continue
        out.append({"videoId": vid, "title": e.get("title") or "", "videoType": None,
                    "artists": [{"name": e.get("channel") or e.get("uploader") or ""}],
                    "duration_seconds": int(e.get("duration") or 0), "views": str(e.get("view_count") or ""),
                    "thumbnails": [{"url": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg", "width": 480}]})
    return out


def search_videos(q, limit=20, web=False):
    """Music uploaded by YouTube channels: creators' own songs, plus other people's
    uploads like lyric videos, sped up / slowed versions, covers and remixes."""
    out = []
    # (20: YouTube sends 20 results at a time, so asking for more means a second, slower round trip)
    for r in (search_web(q) if web else yt.search(q, filter="videos", limit=limit)):
        if not r.get("videoId"):
            continue                       # (the plain audio "song" uploads stay: if the song search left
                                           # a song out, e.g. an age-restricted one, it still shows up here)
        t = norm(r)
        channel = re.sub(r"\s*(- Topic|VEVO)$", "", t["artist"] or "").strip()
        raw = t["title"]
        lyric = bool(LYRIC.search(raw)) or bool(re.search(r"\blyric video\b", raw, re.I))
        # What kind of upload: a music video can have skits, intros and sound effects in it;
        # lyric videos and "official audio" uploads are just the song.
        if lyric:
            kind = "lyric"
        elif re.search(r"\baudio\b", raw, re.I):
            kind = "audio"
        elif r.get("videoType") == "MUSIC_VIDEO_TYPE_OMV" or re.search(r"\b(official (music )?video|music video|MV)\b", raw, re.I):
            kind = "video"
        else:
            kind = ""
        title = LYRIC.sub("", JUNK.sub("", raw)).strip(" -|") or raw
        artist, via = channel, ""
        # "Artist - Song": the artist is whoever is named, the uploader is the channel
        if " - " in title:
            a, b = (x.strip() for x in title.split(" - ", 1))
            if a and b and simple(b) == simple(channel) and simple(a) != simple(channel):
                a, b = b, a                    # "Song - Artist" on the artist's own channel
            if a and b:
                artist, title = a, b
                if channel and simple(a) != simple(channel):
                    via = channel
        tags = (["Lyric video"] if lyric else ["Audio"] if kind == "audio" else []) + ([f"via {via}"] if via else [])
        # official: certainly the artist's own (an official music video, their "- Topic" or VEVO channel)
        official = r.get("videoType") in ("MUSIC_VIDEO_TYPE_OMV", "MUSIC_VIDEO_TYPE_ATV") or bool(re.search(r"(- Topic|VEVO)$", t["artist"] or ""))
        # own: posted by the channel under its own name, no "Artist - Song" in the title and not someone
        # else's version. (Could be a YouTuber's song, or just any video: search() decides.)
        own = not via and not lyric and artist == channel \
            and not re.search(r"\b(cover|remix|sped up|slowed|nightcore|reverb|8d|karaoke|instrumental)\b", raw, re.I)
        t.update(title=title, artist=artist, album=" · ".join(tags), channel=True, via=bool(via) or lyric, kind=kind,
                 official=official, own=own, uploader=channel, raw=raw)
        out.append(t)
    return out


def squash(s):
    return simple(s or "")


LIVE_RE = re.compile(r"\blive\b|\bunplugged\b|\bconcert\b", re.I)
_LIVE_IN_TITLE = re.compile(r"[\(\[][^\)\]]*\b(live|unplugged|in concert)\b|\s[-|]\s*live\b|\blive (at|from)\b|\bunplugged\b", re.I)
_LIVE_ALBUM = re.compile(r"\bunplugged\b|\blive (at|from|in)\b|[\(\[]live[\)\]]|^live$", re.I)


def is_live(t):
    """A live recording: "(Live)", "- Live at Reading", "MTV Unplugged"... (not a song called "Live Forever")."""
    album = t.get("album") if isinstance(t.get("album"), str) and not t.get("channel") else ""
    return bool(_LIVE_IN_TITLE.search(t.get("raw") or t.get("title") or "") or (album and _LIVE_ALBUM.search(album)))


def fit_words(t, q):
    """How many of the searched words a song (as norm() gives it) has in its title, artist or album."""
    text = squash(" ".join([t.get("title") or "", t.get("artist") or "", t.get("album") or ""]))
    return sum(squash(w) in text for w in q.split() if squash(w))


def fits_search(results, q):
    """True when some of the top results fit the search: its words in their title, artist or album
    (spaces ignored, so "lalaland" fits "La La Land")."""
    words = [squash(w) for w in q.split() if squash(w)]
    if not words:
        return True
    for r in (results or [])[:6]:
        text = squash(" ".join([r.get("title") or "", (r.get("album") or {}).get("name", "") if isinstance(r.get("album"), dict) else "",
                                " ".join(a.get("name", "") for a in r.get("artists") or [])]))
        if sum(w in text for w in words) >= max(1, (len(words) + 1) // 2):
            return True
    return False


NOT_MUSIC = re.compile(r"\b(animatic|vent|how i|how to|reaction|react(s|ing)?|explained|tiktok|shorts?|vlog|podcast|interview|"
                       r"tutorial|lesson|review|meme|episode|ep\.?\s?\d+|full movie|trailer|gameplay|speedrun|"
                       r"documentary|stand-?up|comedy|skit|prank|story ?time|ted ?x?|talk|advice|tips|therapy)\b|#", re.I)


def fix_order(t, songs):
    """ "Song - Artist" titles read the wrong way round ("Imposter Syndrome - Sidney Gish"): when the
    song results say which part is the artist, turn it back."""
    artists = {simple(a) for x in songs for a in (x.get("artist") or "").split(",") if simple(a)}
    pieces = {core(x["title"]) for x in songs}
    up = simple(t.get("uploader"))
    if up in artists and up != simple(t["artist"]) and core(t["artist"]) in pieces and simple(t["artist"]) not in artists:
        # the artist's own channel: "Imposter Syndrome - live at home" -> "Imposter Syndrome (live at home)"
        t["title"], t["artist"] = f"{t['artist']} ({t['title']})", t["uploader"]
        t["album"] = " · ".join(x for x in (t.get("album") or "").split(" · ") if x and not x.startswith("via "))
        return
    if simple(t["title"]) in artists and core(t["artist"]) in pieces and simple(t["artist"]) not in artists:
        t["title"], t["artist"] = t["artist"], t["title"]
        tags = [x for x in (t.get("album") or "").split(" · ") if x and not x.startswith("via ")]
        if t.get("uploader") and simple(t["uploader"]) != simple(t["artist"]):
            tags.append(f"via {t['uploader']}")
        t["album"] = " · ".join(tags)


def upload_rank(t, songs, q=""):
    """Where a YouTube upload goes among the others (lower first):
    0  certainly the artist's: an official video, VEVO/Topic, or the channel of an artist in the song results
    1  an upload of a song that's in the song results (lyric videos, audio uploads of it)
    2  other music: lyric videos, "Artist - Song" uploads, YouTubers' own songs
    3  doesn't look like music: talks, animatics, reactions, #shorts, videos under a minute"""
    artists = {simple(a) for x in songs for a in (x.get("artist") or "").split(",") if simple(a)}
    pieces = {core(x["title"]) for x in songs}
    up = simple(t.get("uploader"))
    if t["official"] or (up and (up in artists or (t.get("own") or simple(t["artist"]) == up) and up in squash(q))):
        return 0                            # (or the channel that was searched for: "jschlatt christmas")
    if NOT_MUSIC.search(t.get("raw") or "") or 0 < (t.get("duration") or 0) < 60:
        return 3
    if core(t["title"]) in pieces and (simple(t["artist"]) in artists or t["kind"] in ("lyric", "audio")):
        return 1
    if t["kind"] in ("lyric", "audio") or not t.get("own"):
        return 2
    return 2.5                              # a channel's own video, not known to be music


@app.get("/api/search")
def search():
    q = request.args.get("q", "").strip()
    if not q:
        return jsonify([])
    t_start = time.time()
    import classical
    q = classical.search_text(q)          # classical: "rach prelude 3 2" -> "rachmaninoff Prelude Op. 3 No. 2"
    is_cl = classical.is_classical(q)
    # Songs from YouTube Music's catalog, plus uploads from YouTube channels, for music
    # that isn't in the catalog (fan albums, YouTubers' songs, covers, remixes...).
    vids = pool.submit(search_videos, q)
    web = None if is_cl else pool.submit(search_videos, q, web=True)     # regular YouTube's results too
    # classical: videos with the sheet music moving along with the recording come first
    scored = pool.submit(search_videos, q + " score") if is_cl else None
    # ...and before those, the piece played by the well-known piano YouTubers (Rousseau and co.)
    pianod = pool.submit(search_videos, q + " piano") if is_cl else None
    sugg = pool.submit(yt.get_search_suggestions, q)
    try:
        res = yt.search(q, filter="songs", limit=20)
    except Exception as e:
        res = None
        err = str(e)
    # Typed differently from how the music is named ("lalaland" for La La Land, a misspelt name)?
    # YouTube Music's own app quietly fixes that; this search doesn't. So when nothing found fits,
    # search again with YouTube's own suggestion.
    try:
        better = next((x for x in sugg.result(timeout=3) if isinstance(x, str) and x.strip().lower() != q.strip().lower()), None)
    except Exception:
        better = None
    respaced = bool(better) and squash(better) == squash(q)          # "lalaland" -> "la la land"
    if res is not None and not is_cl and better and (respaced or not fits_search(res, q)):
        if True:
            try:
                res2 = yt.search(better, filter="songs", limit=20)
                if fits_search(res2, better):
                    log(f"searched for {better!r} instead of {q!r}")
                    q, res, vids = better, res2, pool.submit(search_videos, better)
                    web = pool.submit(search_videos, better, web=True)
            except Exception:
                pass
    took = {"songs": time.time() - t_start}
    out = [norm(r) for r in (res or []) if r.get("videoId")]
    if is_cl:
        out = classical.rank(out, q)      # the right piece, well-known performers, no "music for sleep"
    else:
        # The most played first, among the songs that fit the search best (so other songs by the
        # artist, or a cover that leaves out the artist you typed, stay below). YouTube's order breaks ties.
        out.sort(key=lambda t: (-fit_words(t, q), -t["views"]))
    try:
        more = vids.result(timeout=12)
    except Exception:
        more = []
    if web:
        try:
            seen = {t["id"] for t in more}
            got = web.result(timeout=max(2, 8 - (time.time() - t_start)))
            took[f"regular YouTube ({len(got)})"] = time.time() - t_start
            more += [t for t in got if t["id"] not in seen]
        except Exception as e:
            log(f"regular YouTube search didn't work this time: {type(e).__name__} {str(e)[:150]}")
    took["videos"] = time.time() - t_start
    if res is None and not more:
        return jsonify(error=err), 502
    if not is_cl and not LIVE_RE.search(q):     # (before duplicates are weeded out: a live version mustn't
        out = [t for t in out if not is_live(t)]  #  stand in for the studio one, then go itself)
        more = [t for t in more if not is_live(t)]
    have = {t["id"] for t in out}
    names = {(simple(t["title"]), simple(t["artist"].split(",")[0])) for t in out}
    cores = {(core(t["title"]), simple(t["artist"].split(",")[0])) for t in out}   # (the same artist's song)
    extra = []
    for t in more:
        if t["id"] in have:
            continue
        # A music video of a song that's already listed is left out: the song itself is the
        # clean version (videos often have intros, skits or sound effects). Other people's
        # versions, like lyric videos and covers, stay.
        if t["kind"] == "video" and (core(t["title"]), simple(t["artist"])) in cores:
            continue
        if not t["via"] and (simple(t["title"]), simple(t["artist"])) in names:
            continue
        have.add(t["id"]); extra.append(t)
        if t["official"] and t["kind"] != "video":   # (the artist's own audio upload: their music video goes)
            cores.add((core(t["title"]), simple(t["artist"])))
    for t in extra:
        fix_order(t, out)
    extra.sort(key=lambda t: (upload_rank(t, out, q), {"lyric": 0, "audio": 0, "": 1, "video": 2}[t["kind"]], -t["views"]))
    if is_cl:
        out += extra
    else:
        # One list, the most played / viewed first: songs and uploads together. Only results that miss
        # some of the words you typed, or don't look like music (talks, reactions, shorts), go lower.
        ranks = {t["id"]: upload_rank(t, out, q) for t in extra}
        out = sorted(out + extra, key=lambda t: (ranks.get(t["id"], 0) >= 3, -fit_words(t, q), -t["views"]))
        # Live recordings only when you search for them ("come as you are live")
        if not LIVE_RE.search(q):
            out = [t for t in out if not is_live(t)] or out
        # The artist's own song (or video) first, then lyric videos of it (7clouds and the like), then
        # audio uploads, then anyone else's re-upload, then changed versions of it (bass boosted, sped up,
        # slowed, remixes...), and only then other songs
        if out:
            main, piece = simple(out[0]["artist"].split(",")[0]), core(out[0]["title"])
            said = f"{q} {out[0]['title']}".lower()     # (a word the song's own name has, "Cover Me", isn't a change)
            def group(t):
                if core(t["title"]) != piece or simple(t["artist"].split(",")[0]) != main:
                    return 5
                if any(m.group(0).lower() not in said for m in VIDEO_JUNK.finditer(t.get("raw") or t["title"])):
                    return 4
                if t.get("kind") == "lyric":
                    return 1
                if t.get("kind") == "audio":
                    return 2
                return 3 if t.get("via") else 0
            out.sort(key=group)
    if scored:
        try:
            sv = scored.result(timeout=12)
        except Exception:
            sv = []
        top, seen = [], set()
        for t in sv + more:
            if t["id"] in seen or not classical.score_video(t["raw"], t["uploader"]) or t["duration"] < 60:
                continue
            seen.add(t["id"])
            title = re.sub(r"\s*[\(\[][^\)\]]*\b(score|sheet music)\b[^\)\]]*[\)\]]", "", t["title"], flags=re.I)
            title = re.sub(r"\s*[-|]?\s*\b(with|w/)\s+(the\s+)?(full\s+)?score\b.*$", "", title, flags=re.I).strip(" -|") or t["title"]
            if ":" in title and t["artist"] == t["uploader"]:            # "Composer: Piece"
                a, b = (x.strip() for x in title.split(":", 1))
                if a and b and classical.is_classical(a):
                    t["artist"], title = a, b
            t.update(title=title, kind="score", album="Score video · " + (t["uploader"] or "YouTube"))
            top.append(t)
        # the well-known score channels before anyone else's, and no more than 4
        top.sort(key=lambda t: re.sub(r"\s*-\s*topic$", "", classical.plain(t["uploader"])).strip() not in classical.SCORE_CHANNELS)
        top = top[:4]
        ids = {t["id"] for t in top}
        out = top + [t for t in out if t["id"] not in ids]
    if pianod:
        try:
            pv = pianod.result(timeout=12)
        except Exception:
            pv = []
        top, seen = [], set()
        for t in pv + more:
            if t["id"] in seen or not classical.piano_channel(t["uploader"]) or t["duration"] < 60 \
                    or not classical.fits(t["raw"], q):
                continue
            seen.add(t["id"])
            title = re.sub(r"\s*[\(\[][^\)\]]*\b(piano|synthesia|tutorial)\b[^\)\]]*[\)\]]", "", t["title"], flags=re.I).strip(" -|") or t["title"]
            t.update(title=title, kind="piano", album="Piano" if t["artist"] == t["uploader"] else "Piano · " + t["uploader"])
            top.append(t)
        top = top[:4]
        ids = {t["id"] for t in top}
        out = top + [t for t in out if t["id"] not in ids]
    for t in out:
        if t.get("channel"):
            t["chan"] = t.get("uploader") or ""      # the channel's name (the phone: was a channel searched for?)
        for k in ("raw", "uploader", "official", "own"):
            t.pop(k, None)
    parts = ", ".join(f"{k} at {v:.1f}s" for k, v in took.items())
    log(f"search took {time.time() - t_start:.1f}s ({len(out)} results{', classical' if is_cl else ''}; {parts}); top: "
        + "; ".join(f"{t['title']} by {t['artist']} ({t['views']:,})" for t in out[:3]))
    f = request.args.get("f", "opus")
    # Get the likeliest picks ready ahead of time. Few of them: a burst of lookups after every
    # search looks like a bot to YouTube, which then bot-checks and refuses the PC.
    if has_cookies() and f in FORMATS:
        # Signed in, YouTube doesn't bot-check lookups: get the top 3 fully ready right away, all at
        # once. YouTube holds each song back for an ad's length (~5 s) from its lookup, so that time
        # runs out while you're still reading the results, and tapping one starts it in a second.
        for vid in [t["id"] for t in out[:3]]:
            if ID_RE.match(vid) and not cached(vid, FORMATS[f][1]) and (vid, f) not in search_ready and bg_budget():
                search_ready.add((vid, f))
                search_pool.submit(_ready_now, vid, f)
    else:
        queue_prefetch([t["id"] for t in out[:1]], f)    # the top result: fully ready
        queue_resolve([t["id"] for t in out[1:3]], f)    # the next two: links ready
    return jsonify(out)


# ======================= what's this song? =======================
# The phone records a few seconds through its microphone and sends them here. The PC asks
# Shazam's song recognition what it is (through the free "shazamio" library: unofficial, so
# it can break like yt-dlp sometimes does), then finds that song on YouTube Music.
async def _shazam(path):
    from shazamio import Shazam
    s = Shazam()
    fn = getattr(s, "recognize", None) or s.recognize_song
    return await fn(str(path))


@app.post("/api/recognize")
def recognize():
    data = request.get_data()
    if len(data) < 2000 or len(data) > 8_000_000:
        abort(400)
    try:
        import shazamio  # noqa: F401
    except ImportError:
        return jsonify(error="setup"), 501
    import asyncio, tempfile
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
        f.write(data)
    try:
        out = asyncio.run(_shazam(f.name))
    except Exception as e:
        log(f"song recognition didn't work: {e}")
        return jsonify(error="shazam"), 502
    finally:
        os.unlink(f.name)
    track = (out or {}).get("track")
    if not track:
        return jsonify(found=False)
    title, artist = track.get("title", ""), track.get("subtitle", "")
    images = track.get("images") or {}
    log(f"recognized: {title} by {artist}")
    songs = []
    try:
        songs = [norm(r) for r in yt.search(f"{title} {artist}", filter="songs", limit=6) if r.get("videoId")]
    except Exception:
        pass
    if songs:
        queue_prefetch([songs[0]["id"]], request.args.get("f", "opus"))
    return jsonify(found=True, title=title, artist=artist,
                   art=images.get("coverarthq") or images.get("coverart") or "", songs=songs[:5])


SUGGEST_CACHE = {}


@app.get("/api/suggest")
def suggest():
    """Search suggestions while typing (from YouTube Music)."""
    q = request.args.get("q", "").strip()[:100]
    if not q:
        return jsonify([])
    key = q.lower()
    if key not in SUGGEST_CACHE:
        try:
            res = yt.get_search_suggestions(q)
        except Exception:
            return jsonify([])
        if len(SUGGEST_CACHE) > 500:
            SUGGEST_CACHE.clear()
        SUGGEST_CACHE[key] = [x for x in res if isinstance(x, str)][:8]
    return jsonify(SUGGEST_CACHE[key])


@app.get("/api/radio/<vid>")
def radio(vid):
    """Song radio = YouTube Music's recommendations based on one song."""
    if not ID_RE.match(vid):
        abort(404)
    try:
        return jsonify(radio_tracks(vid))
    except Exception as e:
        return jsonify(error=str(e)), 502


def radio_tracks(vid, limit=40):
    wp = yt.get_watch_playlist(videoId=vid, limit=limit, radio=True)
    tracks = [t for t in wp.get("tracks", []) if t.get("videoId")]
    songs = [t for t in tracks if t.get("videoType") == "MUSIC_VIDEO_TYPE_ATV"]
    official = songs or [t for t in tracks if t.get("videoType") in OFFICIAL]
    return [norm(t) for t in official if t["videoId"] != vid]


# ======================= artist pages, albums, importing playlists =======================
ARTIST_TTL = 24 * 3600
artist_cache: dict[str, tuple[float, dict]] = {}
BROWSE_RE = re.compile(r"^[A-Za-z0-9_-]{10,64}$")


def shelf(a, key, kind):
    """An artist's albums or singles: title, year, cover, and the id to open it with."""
    out = []
    for x in (a.get(key) or {}).get("results") or []:
        if x.get("browseId") and x.get("title"):
            out.append({"id": x["browseId"], "title": x["title"], "year": str(x.get("year") or ""),
                        "art": big_art(x.get("thumbnails")), "kind": kind})
    return out


def artist_page(name="", browse=""):
    """An artist: picture, a few lines about them, top songs, albums, singles and similar artists.
    Found by name (YouTube Music's best matching artist) unless their id is known."""
    key = browse or "n:" + plain(name)
    hit = artist_cache.get(key)
    if hit and time.time() - hit[0] < ARTIST_TTL:
        return hit[1]
    if not browse:
        found = [r for r in (yt.search(name, filter="artists", limit=6) or []) if r.get("browseId")]
        same = [r for r in found if plain(r.get("artist") or "") == plain(name)]
        if not (same or found):
            return None
        browse = (same or found)[0]["browseId"]
    a = yt.get_artist(browse)
    songs = [norm(t) for t in ((a.get("songs") or {}).get("results") or []) if t.get("videoId")]
    more = (a.get("songs") or {}).get("browseId")
    if more:                                   # the full "Top songs" list, not just the first 5
        try:
            full = [norm(t) for t in (yt.get_playlist(more, limit=40).get("tracks") or []) if t.get("videoId")]
            # (the artist page's first few songs come without their length: take the full list's copy)
            by_id = {t["id"]: t for t in full}
            songs = [by_id.get(t["id"], t) for t in songs]
            seen = {t["id"] for t in songs}
            songs += [t for t in full if t["id"] not in seen]
        except Exception:
            pass
    from_videos = not songs
    if from_videos:    # (YouTube Music hides an artist's songs in some places: their videos instead)
        songs = [norm(t) for t in ((a.get("videos") or {}).get("results") or []) if t.get("videoId")]
    page = {"id": browse, "name": a.get("name") or name, "about": (a.get("description") or "").strip()[:1200],
            "art": big_art(a.get("thumbnails")), "listeners": a.get("monthlyListeners") or "",
            "songs": songs[:40], "albums": shelf(a, "albums", "Album"), "singles": shelf(a, "singles", "Single"),
            "related": [{"id": r["browseId"], "name": r.get("title") or "", "art": big_art(r.get("thumbnails"))}
                        for r in ((a.get("related") or {}).get("results") or []) if r.get("browseId")][:12]}
    log(f"artist page: {(name or browse)[:60]!r} -> {page['name'][:60]!r}: {len(page['songs'])} songs"
        + (" (their videos: YouTube Music hid their songs here)" if from_videos else "")
        + f", {len(page['albums'])} albums, {len(page['singles'])} singles"
        + (f", {sum(1 for s in page['songs'] if not s.get('duration'))} songs without a length"
           if any(not s.get("duration") for s in page["songs"]) else ""))
    if len(artist_cache) > 300:
        artist_cache.clear()
    artist_cache[key] = artist_cache[browse] = (time.time(), page)
    return page


@app.get("/api/artist")
def artist():
    name, browse = request.args.get("name", "").strip()[:200], request.args.get("id", "").strip()
    if browse and not BROWSE_RE.match(browse):
        abort(400)
    if not name and not browse:
        abort(400)
    try:
        page = artist_page(name, browse)
    except Exception as e:
        log(f"artist page: {(name or browse)[:60]!r} didn't work: {str(e)[:150]}")
        return jsonify(error=str(e)[:200]), 502
    if not page:
        log(f"artist page: no artist found for {name[:60]!r}")
    return jsonify(page) if page else (jsonify(error="not found"), 404)


@app.get("/api/album/<browse>")
def album(browse):
    if not BROWSE_RE.match(browse):
        abort(400)
    try:
        a = yt.get_album(browse)
    except Exception as e:
        return jsonify(error=str(e)[:200]), 502
    cover = big_art(a.get("thumbnails"))
    tracks = []
    for t in a.get("tracks") or []:
        if t.get("videoId"):
            n = norm(t)
            n["album"] = n["album"] or a.get("title") or ""
            n["art"] = n["art"] or cover
            tracks.append(n)
    return jsonify(title=a.get("title") or "", artist=", ".join(x.get("name", "") for x in a.get("artists") or []),
                   year=str(a.get("year") or ""), art=cover, tracks=tracks)


PLAYLIST_RE = re.compile(r"(?:(?:^|[?&])list=|/browse/VL|^)((?:PL|OLAK5uy_|RDCLAK5uy_|LM|VL|FL|UU|OL)[A-Za-z0-9_-]{0,80})")


@app.post("/api/import/youtube")
def import_youtube():
    """A playlist from YouTube or YouTube Music (a link to it): its name and songs."""
    url = str((request.get_json(silent=True) or {}).get("url") or "").strip()[:500]
    m = PLAYLIST_RE.search(url)
    if not m:
        return jsonify(error="That doesn't look like a YouTube or YouTube Music playlist link"), 400
    pid = m.group(1)
    pid = pid[2:] if pid.startswith("VL") else pid
    try:
        pl = yt.get_playlist(pid, limit=500)
    except Exception as e:
        log(f"import: couldn't open the YouTube playlist {pid[:40]}: {str(e)[:150]}")
        return jsonify(error="Couldn't open that playlist (is it public or unlisted?)"), 502
    tracks = [norm(t) for t in pl.get("tracks") or [] if t.get("videoId")]
    gone = sum(1 for t in pl.get("tracks") or [] if not t.get("videoId"))     # removed, or not available here
    log(f"import: YouTube playlist {(pl.get('title') or '?')[:60]!r}: {len(tracks)} songs"
        + (f", {gone} unavailable (removed, or hidden here)" if gone else ""))
    return jsonify(name=(pl.get("title") or "Imported playlist")[:100], tracks=tracks, unavailable=gone)


def match_song(title, artist, dur=0, how=None):
    """The best YouTube Music song for a title and artist (from another app's playlist), or None.
    (how, a list, gets "video" when the song came from regular videos: not in the song catalog here)"""
    title, artist = str(title or "").strip()[:200], str(artist or "").strip()[:200]
    if not title:
        return None
    res = [r for r in (yt.search(f"{title} {artist}".strip(), filter="songs", limit=8) or []) if r.get("videoId")]
    want_t, want_a = plain(song_core(title, artist) or title), plain(main_artist(artist))
    videos = not res
    if videos:   # not in YouTube Music's song catalog (here): regular videos, but only a close match
        res = [r for r in (yt.search(f"{title} {artist}".strip(), filter="videos", limit=10) or []) if r.get("videoId")
               and not video_junk(r.get("title") or "", title, artist, norm(r)["artist"])]

    def score(r):
        n = norm(r)
        got_t, got_a = plain(song_core(n["title"], n["artist"]) or n["title"]), plain(n["artist"])
        sc = 0
        sc += 4 if got_t == want_t else 2 if want_t and (want_t in got_t or got_t in want_t) else 0
        sc += 3 if want_a and want_a in got_a else 0
        if dur and n["duration"]:
            sc += 2 if abs(n["duration"] - dur) <= 3 else 1 if abs(n["duration"] - dur) <= 10 else -1
        return sc
    if videos:
        # a video needs the title and the artist (often only in its title: "Artist - Song (Official Video)"),
        # and a length near the song's; the artist's own channel and the song's length win among those
        def fits(n):
            if not (want_a and want_t and (want_a in plain(n["artist"]) or want_a in plain(n["title"]))
                    and want_t in plain(n["title"])):
                return False
            if dur and n["duration"] and abs(n["duration"] - dur) > 90:
                return False
            if artist_channel(n["artist"], artist):
                return True
            # someone else's upload: only a plain "Artist - Song (Official Video)", not "Song | Afro House Remix",
            # "Song (432Hz)" or "Song - Orchestral Version"
            core = re.sub(r"\s+(?:feat|ft)\.?\s[^\(\[|–-]*", " ", VIDEO_OFFICIAL.sub(" ", n["title"]), flags=re.I)
            # (letters of every script count here: "(แปลไทย)" or "مترجمة" is a fan's translation)
            core = plain(core)
            names = {want_a, plain(artist)}
            return core in {want_t} | {f"{a} {want_t}" for a in names} | {f"{want_t} {a}" for a in names}

        def vscore(n):
            sc = 3 if artist_channel(n["artist"], artist) else 0
            if dur and n["duration"]:
                off = abs(n["duration"] - dur)
                sc += 3 if off <= 5 else 2 if off <= 15 else 1 if off <= 40 else 0
            return sc
        ok = [n for n in map(norm, res) if fits(n)]
        if how is not None:
            how.append("video")
        return max(ok, key=vscore) if ok else None
    best = max(res, key=score, default=None)
    return norm(best) if best is not None and score(best) >= 4 else None


VIDEO_JUNK = re.compile(r"\b(?:slowed|reverb|sped ?up|nightcore|8d audio|karaoke|instrumental|cover|reaction|remix|live|"
                        r"1 hour|loop|drums?|drumless|play ?along|tutorial|lesson|backing track|bass boosted?|mashup|"
                        r"acapella|a cappella|vocals only|no vocals|piano version|guitar)\b", re.I)
VIDEO_OFFICIAL = re.compile(r"[\(\[](?:official|music video|video|audio|lyrics?|lyric video|visuali[sz]er|hd|hq|4k|"
                            r"remaster|explicit|clean|m/v|mv)[^\)\]]*[\)\]]", re.I)
VIDEO_FAN = re.compile(r"\b(?:lyrics?|letra|paroles|testo|tradu[cç]|subtitulad|español|vietsub|legendad)", re.I)


def video_junk(vtitle, title, artist, uploader):
    """A video that isn't the song itself (a cover, a slowed version, a drum play-along...), or a fan's
    lyrics/translation upload. A word the song's own title has ("Despacito - Remix") doesn't count."""
    want = (title or "").lower()
    for m in VIDEO_JUNK.finditer(vtitle):
        if m.group(0).lower() not in want:
            return True
    # lyric videos are fine from the artist's own channel, not from someone else's
    return bool(VIDEO_FAN.search(vtitle)) and not artist_channel(uploader, artist)


def artist_channel(uploader, artist):
    """The artist's own channel: "Mitski", "Mitski - Topic", "MitskiVEVO", "Mitski Official"
    (not a fan channel that has their name in it, like "ExitMusicAr - Radiohead Argentina")."""
    u, a = plain(uploader).replace(" ", ""), plain(main_artist(artist)).replace(" ", "")
    return bool(a) and u in {a, a + "topic", a + "vevo", a + "official", "official" + a, a + "music", "the" + a}


@app.post("/api/import/match")
def import_match():
    """Songs from another app's playlist (title, artist, length in seconds), up to 25 at a time:
    each one's YouTube Music match, or null where none was good enough."""
    rows = ((request.get_json(silent=True) or {}).get("rows") or [])[:25]
    if not isinstance(rows, list):
        abort(400)
    rows = [r if isinstance(r, dict) else {} for r in rows]

    def one(r):
        how = []
        try:
            return match_song(r.get("title"), r.get("artist"), float(r.get("duration") or 0), how), how
        except Exception as e:
            return None, ["error: " + str(e)[:80]]
    got = list(pool.map(one, rows))
    tracks = [m for m, _ in got]
    if rows:
        def name(r):
            return f"{str(r.get('title') or '?')[:50]} / {str(r.get('artist') or '?')[:30]}"
        videos = [name(r) for r, (m, how) in zip(rows, got) if m and "video" in how]
        missed = [name(r) + (f" ({how[-1]})" if how and how[-1].startswith("error") else "")
                  for r, (m, how) in zip(rows, got) if not m]
        hidden = sum(1 for _, how in got if "video" in how)
        log(f"import: matched {len(rows) - len(missed)} of {len(rows)} songs"
            + (f"; {hidden} not in YouTube Music's song catalog here ({len(videos)} found as videos)" if hidden else "")
            + (f"; as videos: {'; '.join(videos)[:400]}" if videos else "")
            + (f"; no match: {'; '.join(missed)[:400]}" if missed else ""))
    return jsonify(tracks=tracks)


# ======================= controlling one device from another =======================
# Each device playing music tells the PC what's on every few seconds; the others can show it
# ("Playing on iPhone") and send it play/pause/next/previous/seek, which it picks up with its next
# report (or by asking, while Waltz is open on it).
REMOTE: dict[str, dict] = {}            # device id -> what it's playing
REMOTE_CMDS: dict[str, list] = {}       # device id -> commands waiting for it
REMOTE_ACTIONS = ("play", "pause", "next", "prev", "seek")
DEV_RE = re.compile(r"^[A-Za-z0-9_-]{6,40}$")
remote_lock = threading.Lock()


def remote_take(dev):
    with remote_lock:
        now = time.time()
        cmds = [c for c in REMOTE_CMDS.pop(dev, []) if now - c["at"] < 30]
    return [{"action": c["action"], "value": c["value"]} for c in cmds]


@app.post("/api/remote/beat")
def remote_beat():
    b = request.get_json(silent=True) or {}
    dev = str(b.get("dev") or "")
    if not DEV_RE.match(dev):
        abort(400)
    t = b.get("track") if isinstance(b.get("track"), dict) else None
    with remote_lock:
        if t and t.get("id"):
            REMOTE[dev] = {"dev": dev, "name": str(b.get("name") or "Another device")[:40],
                           "track": {k: str(t.get(k) or "")[:300] for k in ("id", "title", "artist", "album", "art")},
                           "duration": float(b.get("duration") or 0), "position": float(b.get("position") or 0),
                           "paused": bool(b.get("paused")), "at": time.time()}
        else:
            REMOTE.pop(dev, None)
        for k in [k for k, v in REMOTE.items() if time.time() - v["at"] > 600]:
            REMOTE.pop(k, None)
    return jsonify(cmds=remote_take(dev))


@app.get("/api/remote")
def remote_state():
    """What another device is playing (the one that reported last), for this one to show."""
    me, now = request.args.get("dev", ""), time.time()
    with remote_lock:
        others = [v for k, v in REMOTE.items() if k != me and now - v["at"] < 30]
    if not others:
        return jsonify(playing=None)
    v = dict(max(others, key=lambda v: (not v["paused"], v["at"])))
    if not v["paused"]:
        v["position"] = min(v["position"] + now - v["at"], v["duration"] or 1e9)
    v["age"] = round(now - v["at"], 1)
    return jsonify(playing=v, cmds=remote_take(me) if DEV_RE.match(me) else [])


@app.post("/api/remote/command")
def remote_command():
    b = request.get_json(silent=True) or {}
    dev, action = str(b.get("dev") or ""), str(b.get("action") or "")
    if not DEV_RE.match(dev) or action not in REMOTE_ACTIONS:
        return jsonify(error="bad command"), 400
    try:
        value = float(b.get("value") or 0)
    except (TypeError, ValueError):
        value = 0.0
    with remote_lock:
        q = REMOTE_CMDS.setdefault(dev, [])
        q.append({"action": action, "value": value, "at": time.time()})
        del q[:-10]
    return jsonify(ok=True)


# ======================= Home feed =======================
home_cache: dict[str, tuple[float, dict]] = {}
HOME_TTL = 3 * 3600
pool = ThreadPoolExecutor(max_workers=12)   # searches run side by side (a classical search is 4 at once)


def yt_home_shelves():
    """YouTube Music's own Home shelves (Quick picks, etc.), songs only."""
    out = []
    try:
        for shelf in yt.get_home(limit=6) or []:
            items = [c for c in shelf.get("contents") or [] if isinstance(c, dict) and c.get("videoId")
                     and c.get("videoType", "MUSIC_VIDEO_TYPE_ATV") in OFFICIAL]
            tracks = []
            for c in items:
                try:
                    tracks.append(norm(c))
                except Exception:
                    pass
            if len(tracks) >= 4:
                out.append({"title": shelf.get("title") or "From YouTube Music", "tracks": tracks[:20]})
    except Exception:
        pass
    return out[:4]


@app.get("/api/home")
def home():
    seeds = [x for x in request.args.get("seeds", "").split(",") if ID_RE.match(x)][:4]
    key = ",".join(seeds)
    hit = home_cache.get(key)
    if hit and time.time() - hit[0] < HOME_TTL:
        return jsonify(hit[1])
    shelves_job = pool.submit(yt_home_shelves)
    jobs = [(vid, pool.submit(radio_tracks, vid, 30)) for vid in seeds]
    mixes = []
    for vid, job in jobs:
        try:
            tracks = job.result(timeout=30)[:20]
            if tracks:
                mixes.append({"seed": vid, "tracks": tracks})
        except Exception:
            pass
    try:
        shelves = shelves_job.result(timeout=30)
    except Exception:
        shelves = []
    data = {"mixes": mixes, "shelves": shelves}
    if mixes or shelves:
        home_cache[key] = (time.time(), data)
    # get the first songs of each list ready, so tapping them starts quickly
    queue_prefetch([t["id"] for m in mixes for t in m["tracks"][:2]] +
                   [t["id"] for sh in shelves for t in sh["tracks"][:2]], request.args.get("f", "opus"))
    return jsonify(data)


# ======================= lyrics =======================
def _get(x, k, default=None):
    return x.get(k, default) if isinstance(x, dict) else getattr(x, k, default)


def yt_lyrics(vid):
    """Lyrics YouTube Music has for this song, or None."""
    bid = yt.get_watch_playlist(videoId=vid, limit=1).get("lyrics")
    if not bid:
        return None
    try:
        ly = yt.get_lyrics(bid, timestamps=True)
    except TypeError:  # older ytmusicapi
        ly = yt.get_lyrics(bid)
    body, src = _get(ly, "lyrics"), _get(ly, "source") or ""
    if isinstance(body, list) and body:
        return {"lines": [{"t": round((_get(x, "start_time") or 0) / 1000, 2), "text": _get(x, "text") or ""} for x in body],
                "source": src}
    if isinstance(body, str) and body.strip():
        return {"text": body.strip(), "source": src}
    return None


def song_name(title):
    """'Havana ft. Young Thug (Lyrics)' -> 'Havana'"""
    t = re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", title or "")
    return re.sub(r"\s+(feat\.?|ft\.?|featuring)\s.*$", "", t, flags=re.I).strip()


def lrclib_lyrics(title, artist, dur):
    """LRCLIB, a free public lyrics library, often with lyrics timed to the song."""
    r = requests.get("https://lrclib.net/api/search", timeout=10, headers={"User-Agent": "Waltz music player"},
                     params={"track_name": song_name(title), "artist_name": artist.split(",")[0].strip()})
    if r.status_code != 200:
        return None
    hits = [h for h in r.json() if h.get("syncedLyrics") or h.get("plainLyrics")]
    if not hits:
        return None
    # closest length first, then ones with timed lyrics
    hits.sort(key=lambda h: (abs((h.get("duration") or 0) - dur) if dur else 0, not h.get("syncedLyrics")))
    h = hits[0]
    timed_ok = not dur or abs((h.get("duration") or 0) - dur) <= 4    # a different length: the timing would be off
    if h.get("syncedLyrics") and timed_ok:
        lines = []
        for ln in h["syncedLyrics"].splitlines():
            m = re.match(r"\[(\d+):(\d+(?:\.\d+)?)\]\s*(.*)", ln)
            if m:
                lines.append({"t": round(int(m[1]) * 60 + float(m[2]), 2), "text": m[3]})
        if lines:
            return {"lines": lines, "source": "Source: LRCLIB"}
    text = h.get("plainLyrics") or re.sub(r"\[\d+:\d+(?:\.\d+)?\]\s*", "", h.get("syncedLyrics") or "")
    return {"text": text.strip(), "source": "Source: LRCLIB"} if text.strip() else None


# "Grilled cheese obama sandwich" (see grilled cheese mode on the player page) has no lyrics anywhere Waltz
# looks. YouTube's automatic captions of one upload of it ("CLEAN", the same 2:06 as the song) are its
# lyrics instead, timed. Only for this song.
CHEESE_CAPTIONS, CHEESE_LENGTH = "3zqDkPCF-5Y", 126


def is_cheese_song(title, artist=""):
    return bool(re.search(r"gril+ed\s*cheese", title or "", re.I) and re.search(r"obama", f"{title} {artist}", re.I))


def caption_lyrics(vid):
    """A video's automatic English captions, as timed lines ({"lines": [{"t", "text"}]}), or None."""
    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": True}
    with yt_dlp.YoutubeDL(with_cookies(opts)) as y:
        info = y.extract_info(f"https://www.youtube.com/watch?v={vid}", download=False)
    subs = {**(info.get("automatic_captions") or {}), **(info.get("subtitles") or {})}
    lang = next((k for k in subs if k in ("en", "en-US", "en-orig")), next((k for k in subs if k.startswith("en")), None))
    url = next((f["url"] for f in subs.get(lang) or [] if f.get("ext") == "json3"), None)
    if not url:
        return None
    lines = []
    for e in requests.get(url, timeout=15).json().get("events") or []:
        text = re.sub(r"\s+", " ", "".join(x.get("utf8", "") for x in e.get("segs") or [])).strip()
        if text and text not in ("[Music]", "[Applause]"):
            lines.append({"t": round(e.get("tStartMs", 0) / 1000, 2), "text": text})
    return {"lines": lines, "source": "Source: YouTube's automatic captions"} if lines else None


@app.get("/api/lyrics/<vid>")
def lyrics(vid):
    if not ID_RE.match(vid):
        abort(404)
    title, artist = request.args.get("title", "")[:200], request.args.get("artist", "")[:200]
    try:
        dur = float(request.args.get("d") or 0)
    except ValueError:
        dur = 0
    path = LYRICS / f"{vid}.json"
    if path.exists():
        data = json.loads(path.read_text("utf-8"))
        # songs with no lyrics get checked again after a week (or now, if the newer lookups never ran)
        fresh = time.time() - path.stat().st_mtime < 7 * 86400 and (data.get("v") == 2 or not title)
        if data.get("lines") or data.get("text") or fresh:
            return jsonify(data)
    data = None
    try:
        data = yt_lyrics(vid)
    except Exception as e:
        if not title:
            return jsonify(error=str(e)[:200]), 502
    # Uploads like lyric videos have no lyrics of their own on YouTube: use the real song's.
    if not data and title:
        try:
            name = song_name(title)
            for r in yt.search(f"{name} {artist}", filter="songs", limit=5):
                if r.get("videoId") and core(r.get("title")) == core(name):
                    data = yt_lyrics(r["videoId"])
                    if data and data.get("lines") and dur and abs((r.get("duration_seconds") or 0) - dur) > 4:
                        data = {"text": "\n".join(x["text"] for x in data["lines"]), "source": data.get("source", "")}
                    break
        except Exception:
            pass
    if not data and title:
        try:
            data = lrclib_lyrics(title, artist, dur)
        except Exception:
            pass
    if not data and is_cheese_song(title, artist):
        try:
            data = caption_lyrics(CHEESE_CAPTIONS)
            if data and dur and abs(dur - CHEESE_LENGTH) > 4:       # (another length: the words, untimed)
                data = {"text": "\n".join(x["text"] for x in data["lines"]), "source": data["source"]}
        except Exception as e:
            log(f"grilled cheese lyrics: {str(e)[:150]}")
    data = data or {"none": True}
    data["v"] = 2
    path.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
    return jsonify(data)


def find_video(vid, title="", artist=""):
    """The official music video that belongs to a song, if there is one."""
    try:
        wp = yt.get_watch_playlist(videoId=vid, limit=1)
        for t in wp.get("tracks", [])[:1]:
            cp = t.get("counterpart") or {}
            if cp.get("videoId"):
                return cp["videoId"]
    except Exception:
        pass
    if title:
        try:
            for r in yt.search(f"{artist} {title}", filter="videos", limit=5):
                if r.get("videoType") == "MUSIC_VIDEO_TYPE_OMV" and title.lower()[:12] in (r.get("title") or "").lower():
                    return r["videoId"]
        except Exception:
            pass
    return None


# ======================= images (album art + music video frame) =======================
IMG_HOSTS = ("i.ytimg.com", "lh3.googleusercontent.com", "yt3.googleusercontent.com")


def fetch(url):
    return urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=15).read()


def compress(raw, max_w, quality):
    im = Image.open(io.BytesIO(raw)).convert("RGB")
    if im.width > max_w:
        im = im.resize((max_w, round(im.height * max_w / im.width)), Image.LANCZOS)
    out = io.BytesIO()
    # WebP: the same picture in about a third less space than JPEG (every iPhone since iOS 14 shows it)
    im.save(out, "WEBP", quality=quality, method=6)
    return out.getvalue()


def art_path(url):
    return IMGS / ("a3_" + hashlib.sha1(url.encode()).hexdigest() + ".webp")


def save_pic(path, data):
    """Save a picture whole or not at all: written under a name of its own, then put in place in one
    step. (Writing straight into it let a second request for the same cover wipe it while the first
    was still sending it: the phone got an empty picture and kept it for 30 days.)"""
    tmp = path.with_name(f"{path.name}.{threading.get_ident()}.tmp")
    tmp.write_bytes(data)
    try:
        os.replace(tmp, path)
    except OSError:          # Windows: the picture is being sent right now (by a request that made it too)
        tmp.unlink(missing_ok=True)
        if not path.exists():
            raise


def img_response(path):
    kind = "image/webp" if path.suffix == ".webp" else "image/jpeg"
    for _ in range(10):    # (Windows won't open a picture in the instant save_pic puts it in place)
        try:
            return send_file(path, mimetype=kind, max_age=60 * 60 * 24 * 30)
        except PermissionError:
            time.sleep(0.03)
    return send_file(path, mimetype=kind, max_age=60 * 60 * 24 * 30)


def square_thumb(raw):
    """A wide video thumbnail made square without cutting anything off: the whole picture in
    the middle, on a blurred, darker copy of itself (and any black bars trimmed first)."""
    from PIL import ImageFilter, ImageEnhance
    im = Image.open(io.BytesIO(raw)).convert("RGB")
    g = im.convert("L")
    px = g.get_flattened_data() if hasattr(g, "get_flattened_data") else g.getdata()   # (getdata goes away in Pillow 14)
    px = list(px)
    rows = [sum(px[y * g.width:(y + 1) * g.width]) / g.width for y in range(g.height)]
    top = next((y for y, v in enumerate(rows) if v > 18), 0)
    bottom = next((y for y in range(len(rows) - 1, -1, -1) if rows[y] > 18), g.height - 1)
    if bottom - top > g.height * 0.4:
        im = im.crop((0, top, im.width, bottom + 1))
    side = max(im.size)
    bg = im.resize((side, side)).filter(ImageFilter.GaussianBlur(side / 18))
    bg = ImageEnhance.Brightness(bg).enhance(0.55)
    bg.paste(im, ((side - im.width) // 2, (side - im.height) // 2))
    out = io.BytesIO()
    bg.save(out, "JPEG", quality=92)
    return out.getvalue()


@app.get("/api/art")
def art():
    url = request.args.get("u", "")
    if urlparse(url).hostname not in IMG_HOSTS:
        abort(400)
    path = art_path(url)
    if not path.exists():
        try:
            raw = fetch(url)
            if urlparse(url).hostname == "i.ytimg.com":   # a video thumbnail: show all of it, as a square cover
                raw = square_thumb(raw)
            save_pic(path, compress(raw, 544, 80))
        except Exception:
            abort(502)
    return img_response(path)


@app.get("/api/backdrop/<vid>")
def backdrop(vid):
    """One sharp frame from the official music video, ~50 KB."""
    if not ID_RE.match(vid):
        abort(404)
    path = IMGS / f"b2_{vid}.webp"
    none = IMGS / f"b_{vid}.none"
    if not path.exists() and not none.exists():
        with lock_for("b" + vid):
            video = request.args.get("video") or find_video(vid, request.args.get("title", ""),
                                                            request.args.get("artist", ""))
            raw = None
            if video and ID_RE.match(video):
                for q in ("maxresdefault", "sddefault", "hqdefault"):
                    try:
                        raw = fetch(f"https://i.ytimg.com/vi/{video}/{q}.jpg")
                        if len(raw) > 2000:
                            break
                    except Exception:
                        raw = None
            if raw:
                save_pic(path, compress(raw, 960, 70))
            else:
                none.touch()
    if none.exists():
        return "", 204
    return img_response(path)


# ======================= audio =======================
def cached(vid, ext):
    p = CACHE / f"{vid}.{ext}"
    return p if p.exists() else None


def prune_cache():
    # (other songs can be downloading meanwhile: their files come and go while this runs)
    stats = {}
    for p in list(CACHE.iterdir()):
        try:
            st = p.stat()
            if ".dl." in p.name or p.name.endswith((".part", ".fix", ".ytdl")):
                if time.time() - st.st_mtime > 86400:       # left over from a download that died
                    p.unlink(missing_ok=True)
            elif p.suffix in (".webm", ".m4a"):
                stats[p] = st
        except OSError:
            pass
    files = list(stats)
    # songs got ready ahead of time but never picked up by the phone: drop after 2 days
    for p in list(files):
        if time.time() - stats[p].st_mtime > 2 * 86400:
            p.unlink(missing_ok=True); files.remove(p)
    old = KEEP_DAYS * 86400
    for folder in (PULSE, SHEETS):   # beat pulses and sheet music (and score videos) of songs not played lately
        for p in folder.glob("*.json") if folder.exists() else []:
            if time.time() - p.stat().st_atime > old and time.time() - p.stat().st_mtime > old:
                p.unlink(missing_ok=True)
                if folder == SHEETS:          # (and its page pictures)
                    import shutil as sh
                    sh.rmtree(SHEETS / p.stem, ignore_errors=True)
    if SHEETS.exists():              # score videos whose sheet music details are gone
        import shutil as sh
        for d in SHEETS.iterdir():
            if d.is_dir() and not (SHEETS / f"{d.name}.json").exists() and time.time() - d.stat().st_mtime > old:
                sh.rmtree(d, ignore_errors=True)
    for folder in (IMGS, LYRICS):    # album art, video frames and lyrics not used lately
        for p in folder.iterdir() if folder.exists() else []:
            try:
                st = p.stat()
                if p.is_file() and time.time() - max(st.st_atime, st.st_mtime) > old:
                    p.unlink(missing_ok=True)
            except OSError:
                pass
    total, limit = sum(stats[p].st_size for p in files), CACHE_GB * 1024 ** 3
    for p in sorted(files, key=lambda p: stats[p].st_mtime):
        if total <= limit:
            break
        total -= stats[p].st_size
        p.unlink(missing_ok=True)


# ---- keeping the data folder small ----
OLD_DIRS = ("pulse", "pulse2", "pulse3", "pulse4", "notes", "scores")   # left by older versions of Waltz
IMGS_MB = float(os.environ.get("WALTZ_IMAGES_MB", 40))   # pictures kept on the PC at most (the phone keeps its own)


def _size(p):
    try:
        if p.is_file():
            return p.stat().st_size
        return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
    except OSError:
        return 0


def _rmtree(p):
    """Delete a folder, read-only files too (OneDrive and Windows can mark them so)."""
    import shutil
    import stat

    def again(func, path, _):
        try:
            os.chmod(path, stat.S_IWRITE)
            func(path)
        except OSError:
            pass
    shutil.rmtree(p, onerror=again)
    return not p.exists()


def tidy_storage():
    """Removes what Waltz no longer needs: folders older versions left, old-style pictures,
    sheet music files not used lately, and the oldest pictures past the limit. Then the songs
    (prune_cache). Says in the log how much it freed."""
    freed, kept_back = 0, []
    # Once (2.86): the PC's saved songs go. Before 2.80, an age-restricted song could be saved as
    # someone else's version (a piano cover) and played as that from then on. They're only kept for
    # quicker replays, and come back when played.
    once = DATA / "cache_reset_286.txt"
    if not once.exists():
        for p in list(CACHE.iterdir()):
            try:
                if time.time() - p.stat().st_mtime > 120:     # (not one being downloaded right now)
                    n = p.stat().st_size
                    p.unlink()
                    freed += n
            except OSError:
                pass
        try:
            STAND_FILE.unlink(missing_ok=True)
            once.write_text("done")
        except OSError:
            pass
    old_log = DATA / "tunes.old.log"           # the log from before the last 5 MB (the current one stays)
    if old_log.exists():
        try:
            n = old_log.stat().st_size
            old_log.unlink()
            freed += n
        except OSError:
            pass
    for name in OLD_DIRS:
        p = DATA / name
        if p.exists():
            n = _size(p)
            if _rmtree(p):
                freed += n
            else:
                kept_back.append(name)
    old = time.time() - KEEP_DAYS * 86400
    for folder, pattern in ((IMGS, "a_*.jpg"), (IMGS, "a2_*.jpg"), (IMGS, "b_*.jpg"), (MUTOPIA, "*")):
        for f in list(folder.rglob(pattern)) if folder.exists() else []:
            try:
                st = f.stat()
                if f.is_file() and (pattern != "*" or max(st.st_atime, st.st_mtime) < old):
                    f.unlink()
                    freed += st.st_size
            except OSError:
                pass
    if IMGS.exists():
        pics = []
        for f in IMGS.iterdir():
            try:
                st = f.stat()
                if f.is_file():
                    pics.append((max(st.st_atime, st.st_mtime), st.st_size, f))
            except OSError:
                pass
        total = sum(x[1] for x in pics)
        for _, size, f in sorted(pics):
            if total <= IMGS_MB * 1024 * 1024:
                break
            f.unlink(missing_ok=True)
            total -= size
            freed += size
    try:
        prune_cache()
    except Exception as e:
        log(f"cleaning up songs didn't work: {e}")
    if freed > 1024 * 1024:
        log(f"storage: freed {freed / 1024 / 1024:.0f} MB of things Waltz no longer needs")
    if kept_back:
        log(f"storage: couldn't delete the old folders {', '.join(kept_back)} in data (in use, or OneDrive?): "
            "they're safe to delete by hand")
    return freed, kept_back


@app.post("/api/tidy")
def tidy_now():
    """Settings > Clean up the PC: the same clean-up as every 6 hours, right now."""
    freed, kept_back = tidy_storage()
    return jsonify(freed_mb=round(freed / 1024 / 1024, 1), kept_back=kept_back,
                   data_mb=round(_size(DATA) / 1024 / 1024))


def tidy_keeper():
    time.sleep(30)
    while True:
        try:
            tidy_storage()
        except Exception as e:
            log(f"storage clean-up didn't work: {e}")
        time.sleep(6 * 3600)


RESOLVED: dict = {}          # (vid, fmt) -> (time, url, headers): where YouTube has the audio file
RESOLVE_TTL = 3 * 3600       # YouTube's links last ~6 hours
http = requests.Session()
# YouTube slows down (or cuts off) any one request for more than ~10 MB of a file: a long piece
# (a symphony's movement, say) then stalls partway. So songs are fetched in pieces smaller than that.
YT_PIECE = int(os.environ.get("WALTZ_YT_PIECE", 8 * 1024 * 1024))


PLAYLIST_ONLY: dict = {}   # songs YouTube only offers as a streaming playlist, and since when
QUICK_OFF = [0.0]   # until when the quick yt-dlp lookup is skipped (YouTube bot-checks it)


URL_YDL: dict = {}      # audio link -> the yt-dlp that found it
URL_INFO: dict = {}     # audio link -> yt-dlp's details for it (to let that yt-dlp download it, see download)
DIRECT_REFUSED: dict = {}   # audio links YouTube refused to hand to Waltz directly


class _YdlResponse:
    """yt-dlp's answer, looking like the requests answer the rest of the code expects."""
    def __init__(self, r):
        self.r, self.status_code, self.headers = r, r.status, r.headers

    def iter_content(self, n):
        while True:
            chunk = self.r.read(n)
            if not chunk:
                return
            yield chunk

    @property
    def content(self):
        return b"".join(self.iter_content(64 * 1024))

    def close(self):
        try:
            self.r.close()
        except Exception:
            pass


def _ydl_get(url, headers):
    """Fetch through the very yt-dlp that found the link: its cookies, headers and connection,
    exactly as when yt-dlp downloads a song itself (which YouTube allows)."""
    y = URL_YDL.get(url)
    if y is None:
        return None
    from yt_dlp.networking import Request
    try:
        return _YdlResponse(y.urlopen(Request(url, headers=headers)))
    except Exception as e:
        log(f"YouTube refused yt-dlp's ask too: {str(e)[:150]}")
        return None


AVAILABLE_AT: dict = {}   # audio link -> when YouTube lets it be downloaded (after the ad's time)
EARLY: list = []          # how many seconds before the ad time was up YouTube let songs through


def yt_open(url, headers, start, end=None):
    """Asks YouTube for the first piece from `start` (to `end` at most): the response, or None."""
    ready_at = AVAILABLE_AT.get(url, 0) + 0.3
    if ready_at > time.time():
        # YouTube said when the song's ad time is up. Try a little sooner in case it lets the song
        # through early (one small ask every 0.5 s), else wait until then. (It does: ~2 s early.)
        probe = {**headers, "Accept-Encoding": "identity", "Range": "bytes=0-1"}
        # (YouTube lets songs through at most ~2-3 s early, so asking sooner than 3 s before is
        # just more refusals, which look odd to YouTube)
        if ready_at - time.time() > 3.3:
            time.sleep(ready_at - time.time() - 3.3)
        while ready_at - time.time() > 0.5:
            try:
                r = http.get(url, headers=probe, timeout=5)
                ok = r.status_code == 206
                r.close()
            except requests.RequestException:
                ok = False
            if ok:
                left = ready_at - 0.3 - time.time()
                if len(EARLY) < 30:
                    EARLY.append(left)
                    if len(EARLY) in (1, 5, 30):
                        log(f"YouTube let a song through {left:.1f}s before its ad time was up "
                            f"(so far: {len(EARLY)} songs, {sum(EARLY) / len(EARLY):.1f}s early on average)")
                break
            time.sleep(0.5)
        else:
            time.sleep(max(0, ready_at - time.time()))
    stop = start + YT_PIECE - 1 if end is None else min(end, start + YT_PIECE - 1)
    # (no compression, as yt-dlp asks when it downloads a song: YouTube refused some of Waltz's asks)
    h = {**headers, "Accept-Encoding": "identity", "Range": f"bytes={start}-{stop}"}
    r = None
    if url not in DIRECT_REFUSED:
        r = http.get(url, headers=h, stream=True, timeout=15)
        if r.status_code != 206 or "/" not in r.headers.get("Content-Range", ""):
            if r.status_code == 403:
                DIRECT_REFUSED[url] = True
                if len(DIRECT_REFUSED) > 400:
                    DIRECT_REFUSED.clear()
            else:
                log(f"YouTube answered bytes {start}-{stop} with {r.status_code} ({r.headers.get('Content-Type', '?')}, "
                    f"{r.headers.get('Content-Range') or r.headers.get('Content-Length') or 'no size'})")
            r.close()
            r = None
    if r is None and url in DIRECT_REFUSED:
        r = _ydl_get(url, h)                 # YouTube said no to the direct ask: ask the way yt-dlp does
        if r is not None and (r.status_code != 206 or "/" not in r.headers.get("Content-Range", "")):
            log(f"yt-dlp's ask for bytes {start}-{stop} got {r.status_code}")
            r.close()
            r = None
    return r


def yt_total(r):
    return int(r.headers["Content-Range"].rsplit("/", 1)[1])


def yt_pieces(url, headers, start, end, first=None):
    """The file's bytes start..end (inclusive), piece after piece (a piece that breaks off is
    asked for again from where it stopped)."""
    pos, tries = start, 0
    while pos <= end:
        r = first or yt_open(url, headers, pos, end)
        first = None
        if r is None:
            log(f"YouTube stopped sending a song at byte {pos} of {end + 1}")
            raise RuntimeError("YouTube stopped sending the song")
        got = 0
        try:
            for chunk in r.iter_content(64 * 1024):
                if chunk:
                    got += len(chunk)
                    pos += len(chunk)
                    yield chunk
        except (requests.RequestException, OSError):
            pass
        finally:
            r.close()
        if got:
            tries = 0
        else:
            tries += 1
            if tries >= 3:
                log(f"YouTube sent nothing more of a song at byte {pos} of {end + 1}")
                raise RuntimeError("YouTube stopped sending the song")


# Warm yt-dlps, shared by every thread. A fresh one first has to fetch YouTube's player code and
# work out its puzzle (several seconds); one that has done that finds the next songs in ~1-2 s.
# (A yt-dlp can't be used by two threads at once, so each is lent out to one at a time.)
_ydl_free: dict = {}
_ydl_lock = threading.Lock()


class _PotLog:
    """yt-dlp's problems with PO tokens (it couldn't get one, or one was missing) go in the PC log,
    at most 6 an hour. The routine lines (which helpers exist, a token was made) are left out."""
    seen: list = []
    ROUTINE = ("[pot:bgutil:script", "Cache Providers", "Cache Spec", "PO Token Providers", "Detected experiment",
               "No base_url", "Generating a", "Retrieved a",
               "Missing required Data Sync ID")   # (signed in, the TV app needs no PO token: harmless)

    def _note(self, msg):
        if "[pot" not in msg and "PO Token" not in msg and "po_token" not in msg:
            return
        if any(x in msg for x in _PotLog.ROUTINE):
            return
        now = time.time()
        _PotLog.seen[:] = [t for t in _PotLog.seen if now - t < 3600]
        if len(_PotLog.seen) < 6:
            _PotLog.seen.append(now)
            log("yt-dlp: " + re.sub(r"\s+", " ", msg)[:250])

    def debug(self, msg):
        self._note(msg)

    def info(self, msg):
        self._note(msg)

    def warning(self, msg):
        self._note(msg)

    def error(self, msg):
        pass


# No more than 3 YouTube lookups at once (a burst of them looks like a bot).
_lookups = threading.Semaphore(3)


# A spare YouTube account (optional): with its cookies in data/youtube_cookies.txt, yt-dlp asks
# YouTube signed in, and YouTube stops treating the PC as a bot. Never use your main account:
# YouTube can restrict an account used this way. (The quick way can't sign in, so it never uses it.)
COOKIES = DATA / "youtube_cookies.txt"
_cookie_note = [None]


# The account is used only for songs you ask for. What Waltz gets ready by itself (the next song, top
# search results, smart downloads) is looked up signed out: that's most lookups, and YouTube limits
# how many one account makes, so the account stays well clear of that limit.
_tl = threading.local()


def in_background():
    return getattr(_tl, "bg", False)


def background_thread():
    _tl.bg = True


def has_cookies():
    """Signed in to YouTube (and the account isn't resting after YouTube rate-limited it)."""
    if in_background():
        return False
    if time.time() < RATE_UNTIL[0]:
        return False
    if RATE_UNTIL[0]:
        RATE_UNTIL[0] = 0.0
        log("the account's rest is over: signed in to YouTube again")
        try:
            RATE_FILE.write_text("0")
        except OSError:
            pass
        forget_stand_ins()
    return COOKIES.is_file() and COOKIES.stat().st_size > 100


# YouTube limits how many songs one account looks up ("The current session has been rate-limited by
# YouTube for up to an hour"). Asking again while limited only keeps it limited, so then Waltz goes on
# signed out (the way it worked before the account) until the hour is up.
RATE_FILE = DATA / "account_rest.txt"      # (kept across restarts, so a restart doesn't cut the rest short)
try:
    RATE_UNTIL = [float(RATE_FILE.read_text().strip() or 0)]
except (OSError, ValueError):
    RATE_UNTIL = [0.0]
LIMIT_RE = re.compile(r"rate-limited|not a bot", re.I)


def note_limit(e):
    """True when this error is YouTube rate-limiting the account: the account then rests."""
    if not LIMIT_RE.search(str(e)) or not has_cookies():
        return False
    RATE_UNTIL[0] = time.time() + 3600
    try:
        RATE_FILE.write_text(str(RATE_UNTIL[0]))
    except OSError:
        pass
    log("YouTube rate-limited the account (too many songs looked up): Waltz goes on signed out until "
        f"{time.strftime('%H:%M', time.localtime(RATE_UNTIL[0]))}, so the limit can wear off. "
        "Songs take a few seconds longer meanwhile")
    return True


def first_clients():
    """The apps the full way asks as first. Signed in, YouTube's TV app alone is enough: one ask
    instead of three or four, and it needs no PO token."""
    if not has_cookies():
        return PO_FIRST
    return SIGNED_IN_CLIENTS if STUDIO[0] < 3 else ["tv_downgraded"]


# Signed in, Waltz asks as YouTube's TV app. (Another app can be tried with WALTZ_SIGNED_IN_CLIENTS
# in service\env.bat; if it fails 3 times in a row, the TV app is used again. YouTube Studio,
# "web_creator", was tried in 2.59: it gave no plain audio file.)
SIGNED_IN_CLIENTS = [c for c in os.environ.get("WALTZ_SIGNED_IN_CLIENTS", "tv_downgraded").split(",") if c]
STUDIO = [0]          # YouTube Studio's failures in a row


SKIP_PAGE = [True]    # signed in, skip YouTube's watch page in lookups (turned off if lookups fail)
PAGE_FAILS = [0]


def studio_result(ok):
    if not has_cookies() or SIGNED_IN_CLIENTS == ["tv_downgraded"] or STUDIO[0] >= 3:
        return
    STUDIO[0] = 0 if ok else STUDIO[0] + 1
    if STUDIO[0] == 3:
        log(f"asking as {', '.join(SIGNED_IN_CLIENTS)} failed 3 times in a row: asking as YouTube's TV app from now on")


def full_url(vid):
    """The link the full way looks up. Signed in, a music.youtube.com link makes yt-dlp also ask as
    the YouTube Music website, whose audio links YouTube refused (403), so the plain YouTube link is
    used: the same video and the same audio file."""
    return f"https://{'www' if has_cookies() else 'music'}.youtube.com/watch?v={vid}"


def with_cookies(opts):
    have = has_cookies()
    if have != _cookie_note[0] and not in_background():
        _cookie_note[0] = have
        log("YouTube account: signed in with data\\youtube_cookies.txt" if have else
            f"YouTube account: resting until {time.strftime('%H:%M', time.localtime(RATE_UNTIL[0]))} "
            "(YouTube rate-limited it), signed out until then" if time.time() < RATE_UNTIL[0] else
            "YouTube account: none (optional: see 'YouTube's bot checks' in the README)")
    if have:
        opts["cookiefile"] = str(COOKIES)
    return opts


def _new_ydl(fmt, fast):
    opts = {"quiet": True, "no_warnings": True, "noprogress": True, "noplaylist": True, "format": FORMATS[fmt][0],
            "socket_timeout": 20}           # a stuck connection to YouTube gives an error, instead of waiting forever
    if fast in ("po", "po_all"):
        opts.update(verbose=True, logger=_PotLog(), no_warnings=False)
    if fast is True:
        # The quick way: ask as YouTube's Apple Vision Pro app only. That app's links need no
        # player code (no puzzle for Deno to solve) and no PO token, so with the web page, the
        # player code and the extra lookups skipped, finding a song is a single request to
        # YouTube instead of several. (It can't play "made for kids" videos: those, and
        # anything else it can't do, go the full way.)
        opts["extractor_args"] = {"youtube": {"player_client": ["visionos"],
                                              "player_skip": ["webpage", "js", "initial_data"],
                                              "skip": ["hls", "dash", "translated_subs"]}}
    elif fast == "po":
        opts["extractor_args"] = {"youtube": {"player_client": first_clients()}}
        if has_cookies() and SKIP_PAGE[0]:
            # the TV app needs nothing from YouTube's watch page (about 1 MB): one request less
            opts["extractor_args"]["youtube"]["player_skip"] = ["webpage", "initial_data"]
            # the TV app's songs play without a PO token, and one can't be made without the watch
            # page anyway ("Missing required Data Sync ID"): don't try
            if first_clients() == ["tv_downgraded"]:
                opts["extractor_args"]["youtube"]["fetch_pot"] = ["never"]
    elif fast == "po_all":
        opts["extractor_args"] = {"youtube": {"player_client": PO_CLIENTS}}
    if fast is not True:
        with_cookies(opts)
    return yt_dlp.YoutubeDL(opts)


def ydl_info(fmt, fast, url):
    """yt-dlp's details for a link, from a warm yt-dlp if one is free."""
    fast = fast or ("po" if POT_UP[0] or has_cookies() else False)      # the full way also asks as the apps that use PO tokens
    # A warm yt-dlp (already set up, the YouTube player code already worked out) is reused, which
    # saves time on every lookup. (2.43 to 2.64 made a fresh one for the full way, thinking reused
    # ones were refused: the refusals were YouTube's ad time.)
    key = (fmt, fast, tuple(first_clients()) if fast == "po" else (), SKIP_PAGE[0] and has_cookies())
    reuse = True
    with _ydl_lock:
        free = _ydl_free.setdefault(key, [])
        y = free.pop() if free and reuse else None
    if y is None:
        y = _new_ydl(fmt, fast)
    try:
        with _lookups:
            info = y.extract_info(url, download=False)
        if isinstance(info, dict) and info.get("url"):
            if len(URL_YDL) > 400:
                URL_YDL.clear()
            if len(URL_INFO) > 400:
                URL_INFO.clear()
            URL_YDL[info["url"]] = y          # the yt-dlp that found it can also fetch it (see yt_open)
            URL_INFO[info["url"]] = info
        return info
    finally:
        with _ydl_lock:
            if reuse and len(_ydl_free[key]) < 6:
                _ydl_free[key].append(y)


LOG_TAIL = collections.deque(maxlen=300)   # the latest lines, for the PC log screen in the app's Settings


def log(msg):
    line = time.strftime("[%Y-%m-%d %H:%M:%S] ") + msg
    LOG_TAIL.append(line)
    print(line, flush=True)


@app.route("/api/log", methods=["GET", "DELETE"])
def pc_log():
    if request.method == "DELETE":      # clears what the app shows (the log file on the PC stays)
        LOG_TAIL.clear()
        return jsonify(ok=True)
    on_disk = version_info()[0]
    shown = RUNNING_VERSION if on_disk == RUNNING_VERSION else \
        f"{RUNNING_VERSION} running ({on_disk} downloaded: starts after 3 minutes without music, or U in Waltz Control)"
    return jsonify(lines=list(LOG_TAIL), version=shown)


HEADS: dict = {}               # (vid, fmt) -> (first bytes, total size, time)
HEAD_BYTES = 512 * 1024        # about 30 seconds of music


def fetch_head(vid, fmt):
    """Keep the start of a song on the PC, so it can begin playing the moment you tap it."""
    key = (vid, fmt)
    hit = HEADS.get(key)
    if hit and time.time() - hit[2] < RESOLVE_TTL:
        return hit
    _, url, headers = resolve(vid, fmt)
    t0 = time.time()
    r = yt_open(url, headers, 0, HEAD_BYTES - 1)
    if r is None:
        log(f"couldn't get the start of {vid} ({time.time() - t0:.1f}s)")
        raise RuntimeError("no range support")
    try:
        hit = (r.content, yt_total(r), time.time())
    finally:
        r.close()
    while len(HEADS) >= 80:
        HEADS.pop(next(iter(HEADS)))
    HEADS[key] = hit
    log(f"got the start of {vid} in {time.time() - t0:.1f}s")
    return hit


search_ready: set = set()
search_pool = ThreadPoolExecutor(max_workers=3)


def _ready_now(vid, fmt):
    background_thread()
    try:
        download(vid, fmt)
    except Exception as e:
        log(f"{vid}: couldn't get it ready after the search: {str(e)[:150]}")
    finally:
        search_ready.discard((vid, fmt))


@app.post("/api/note")
def phone_note():
    """Something the phone found out, for the PC log (e.g. which audio format it can play)."""
    msg = str((request.get_json(silent=True) or {}).get("msg", ""))[:300]
    if msg:
        log(f"phone: {msg}")
    return jsonify(ok=True)


@app.post("/api/started")
def started():
    """The phone says how long a song took to start playing after it was tapped."""
    b = request.get_json(silent=True) or {}
    vid, ms = str(b.get("id", ""))[:20], b.get("ms")
    if ID_RE.match(vid) and isinstance(ms, (int, float)):
        log(f"{vid}: playing on the phone {ms / 1000:.1f}s after it was tapped ({str(b.get('how', ''))[:200]})")
    return jsonify(ok=True)


# ======================= Discord: "Listening to Waltz" =======================
# The phone says what's playing; the PC tells the Discord app running on it (Rich Presence, over
# Discord's local connection), so your Discord profile shows the song, its cover and time left.
# Only while Discord is open on this PC. To turn it off: set WALTZ_DISCORD=0 in service\env.bat.
DISCORD_APP = os.environ.get("WALTZ_DISCORD_APP", "1580005497984122892")    # the "Waltz" app on Discord
NOW_PLAYING: dict = {"at": 0.0}
_np_changed = threading.Event()


class DiscordIPC:
    """The Discord app's local connection: a named pipe on Windows, a socket elsewhere."""

    def __init__(self):
        self.f = None

    def connect(self):
        import json as _j, struct
        for i in range(10):
            try:
                if sys.platform == "win32":
                    f = open(rf"\\?\pipe\discord-ipc-{i}", "r+b", buffering=0)
                else:
                    import socket
                    base = os.environ.get("XDG_RUNTIME_DIR") or os.environ.get("TMPDIR") or "/tmp"
                    so = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    so.connect(os.path.join(base, f"discord-ipc-{i}"))
                    f = so.makefile("rwb", buffering=0)
            except OSError:
                continue
            self.f = f
            self.send(0, {"v": 1, "client_id": DISCORD_APP})
            op, data = self.recv()
            if data.get("evt") == "READY":
                return True
            self.close()
            return False
        return False

    def send(self, op, payload):
        import json as _j, struct
        body = _j.dumps(payload).encode()
        self.f.write(struct.pack("<II", op, len(body)) + body)
        try:
            self.f.flush()
        except Exception:
            pass

    def recv(self):
        import json as _j, struct
        head = self.f.read(8)
        if len(head) < 8:
            raise OSError("Discord closed the connection")
        op, n = struct.unpack("<II", head)
        return op, _j.loads(self.f.read(n) or b"{}")

    def set_activity(self, activity):
        import uuid
        self.send(1, {"cmd": "SET_ACTIVITY", "args": {"pid": os.getpid(), "activity": activity}, "nonce": str(uuid.uuid4())})
        op, data = self.recv()
        if data.get("evt") == "ERROR":
            if activity and "status_display_type" in activity:     # (an older Discord app: without it)
                return self.set_activity({k: v for k, v in activity.items() if k != "status_display_type"})
            raise RuntimeError(str(data.get("data"))[:200])

    def close(self):
        try:
            self.f and self.f.close()
        except Exception:
            pass
        self.f = None


def _activity():
    """What Discord should show now, or None (nothing playing)."""
    n = dict(NOW_PLAYING)
    if not n.get("id") or n.get("paused") or not n.get("title"):
        return None
    dur, pos = n.get("duration") or 0, n.get("position") or 0
    now = time.time()
    start = n["at"] - pos
    if dur and now > start + dur + 30:       # the phone went quiet after the song ended
        return None
    a = {"type": 2, "status_display_type": 2,          # "Listening to <song>"
         "details": n["title"][:128], "state": (n.get("artist") or "")[:128] or None,
         "assets": {"large_image": n.get("art") or "waltz", "large_text": (n.get("album") or n["title"])[:128]},
         "timestamps": {"start": int(start * 1000)}}
    if dur:
        a["timestamps"]["end"] = int((start + dur) * 1000)
    return {k: v for k, v in a.items() if v is not None}


def discord_keeper():
    ipc, shown, told = DiscordIPC(), "none", False
    while True:
        _np_changed.wait(timeout=30)
        _np_changed.clear()
        want = _activity()
        key = repr(want and {k: v for k, v in want.items() if k != "timestamps"}) + repr(want and want["timestamps"].get("start", 0) // 3000)
        if key == shown and ipc.f:
            continue
        try:
            if not ipc.f and not ipc.connect():
                if not want:
                    shown = key
                time.sleep(30)                     # Discord isn't open on this PC: look again later
                _np_changed.set()
                continue
            if not told:
                told = True
                log("Discord: connected, your profile shows what you play on Waltz")
            ipc.set_activity(want)
            shown = key
        except Exception as e:
            log(f"Discord: couldn't update the status ({str(e)[:150]}); trying again in a minute")
            ipc.close()
            told = False
            time.sleep(60)
            _np_changed.set()


@app.post("/api/nowplaying")
def now_playing():
    """The phone: this song is playing (or paused) at this position."""
    b = request.get_json(silent=True) or {}
    art = str(b.get("art") or "")
    NOW_PLAYING.update(id=str(b.get("id") or "")[:20], title=str(b.get("title") or "")[:200],
                       artist=str(b.get("artist") or "")[:200], album=str(b.get("album") or "")[:200],
                       art=art if art.startswith("https://") and len(art) < 500 else "",
                       duration=float(b.get("duration") or 0), position=float(b.get("position") or 0),
                       paused=bool(b.get("paused")), at=time.time())
    _np_changed.set()
    return jsonify(ok=True)


AGE_RE = re.compile(r"confirm your age|confirmed as adults|age[- ]restricted|inappropriate for some users", re.I)
STAND_IN: dict = {}       # age-restricted video -> another upload of the same song (or None: none found)


def stand_ins(vid):
    """An age-restricted video (YouTube plays those only to accounts confirmed as adults): other
    uploads of the same song, best first: the plain audio from the artist's "- Topic" channel, then
    other videos of it (lyric videos and the like), which YouTube rarely age-restricts.
    (Found nothing: looked for again after 10 minutes.)"""
    if vid in ALTS and (ALTS[vid] or time.time() - NO_STAND.get(vid, 0) < 600):
        return ALTS[vid]
    alts, names, length = [], [], 0
    if vid in META:                                   # the name it had in the search results
        names.append(META[vid])
    try:
        d = (yt.get_song(vid) or {}).get("videoDetails") or {}
        length = int(d.get("lengthSeconds") or 0)
        if d.get("title"):
            names.append((d["title"], re.sub(r"\s*(- Topic|VEVO)$", "", d.get("author") or "")))
    except Exception as e:
        log(f"{vid}: couldn't get its name from YouTube: {str(e)[:150]}")
    for title, artist in names:
        want, who = core(title), simple(f"{title} {artist}")
        if not want:
            continue
        q = f"{JUNK.sub('', title)} {artist}".strip()
        for kind in ("songs", "videos", "web"):
            try:
                results = search_web(q, 10) if kind == "web" else yt.search(q, filter=kind, limit=10)
            except Exception as e:
                log(f"{vid}: couldn't look for another upload of it: {str(e)[:150]}")
                continue
            for r in results:
                got = core(r.get("title"))
                names_r = [simple(x.get("name")) for x in r.get("artists") or [] if x.get("name")]
                same_artist = not names_r or any(n and (n in who or simple(artist) in n) for n in names_r) \
                    or (simple(artist) and simple(artist) in simple(r.get("title")))
                if r.get("videoId") and r["videoId"] != vid and r["videoId"] not in alts and got \
                        and (got in want or want in got) and same_artist:
                    alts.append(r["videoId"])
                    album = (r.get("album") or {}).get("name", "") if isinstance(r.get("album"), dict) else ""
                    TITLES[r["videoId"]] = f"{r.get('title') or ''} {' '.join(x.get('name') or '' for x in r.get('artists') or [])} {album}"
                    LENGTHS[r["videoId"]] = r.get("duration_seconds") or secs(r.get("duration") or r.get("length")) or 0
        if alts:
            break
    # Someone else's version (a piano cover, karaoke, a remix...) only if nothing else plays
    def order(a):
        t = TITLES.get(a, "")
        cover = bool(COVER_RE.search(t)) and not any(COVER_RE.search(n[0] or "") for n in names)
        n = LENGTHS.get(a) or 0
        off = bool(length and n and abs(n - length) > 10)    # a different length: likely another recording
        lyric = bool(LYRIC.search(t) or re.search(r"\blyrics?\b", t, re.I))
        return (cover, off, not lyric)
    alts = sorted(alts, key=order)[:4]
    ALTS[vid] = alts
    if not alts:
        NO_STAND[vid] = time.time()
    log(f"{vid}: YouTube only plays it to accounts confirmed as adults; "
        + (f"trying other uploads of the same song: " + "; ".join(f"{a} ({TITLES.get(a, '').strip()[:60]})" for a in alts) if alts else
           f"no other upload of it found (looked for: {'; '.join(f'{t} by {a}' for t, a in names) or 'no name'})"))
    return alts


ALTS: dict = {}           # age-restricted video -> other uploads of the same song to try
TITLES: dict = {}         # those uploads' titles (and channels, album)
LENGTHS: dict = {}        # and their lengths in seconds
COVER_RE = re.compile(r"\b(cover|piano|karaoke|instrumental|remix|sped up|slowed|nightcore|8d|reverb|"
                      r"acoustic|live|tribute|lullaby|guitar|violin|orchestra|music box|8-bit|tutorial)\b", re.I)
NO_STAND: dict = {}
META: dict = {}           # vid -> (title, artist) as YouTube Music listed it (for stand_in)


FAILED: dict = {}         # vid -> (when, error): a song YouTube just refused, not asked about again for a minute


STAND_FILE = DATA / "stand_ins.txt"     # songs the PC has kept as another upload (see forget_stand_ins)


def forget_stand_ins():
    """Signed in again: age-restricted songs may play as themselves now. Forget the other uploads
    picked while signed out, and the PC's copies of them, so the real one is tried first."""
    try:
        listed = STAND_FILE.read_text().split()
        STAND_FILE.unlink()
    except OSError:
        listed = []
    for vid in set(STAND_IN) | {v for v in listed if ID_RE.match(v)}:
        for p in CACHE.glob(f"{vid}.*"):
            try:
                p.unlink()
            except OSError:
                pass
        for k in [k for k in RESOLVED if k[0] == vid]:
            RESOLVED.pop(k, None)
        FAILED.pop(vid, None)
    STAND_IN.clear(); ALTS.clear(); NO_STAND.clear()


def resolve(vid, fmt):
    f = FAILED.get(vid)
    if f and time.time() - f[0] < 60:
        raise RuntimeError(f[1])
    try:
        return _resolve_or_stand_in(vid, fmt)
    except Exception as e:
        if note_limit(e):                   # the account is resting now: once more, signed out
            try:
                return _resolve_or_stand_in(vid, fmt)
            except Exception as e2:
                e = e2
        if len(FAILED) > 400:
            FAILED.clear()
        FAILED[vid] = (time.time(), str(e)[:300])
        raise e


def _resolve_or_stand_in(vid, fmt):
    try:
        return _resolve(STAND_IN.get(vid) or vid, fmt)
    except Exception as e:
        if not AGE_RE.search(str(e)) or STAND_IN.get(vid):
            raise
        for alt in stand_ins(vid):
            try:
                hit = _resolve(alt, fmt)
            except Exception as e2:
                if AGE_RE.search(str(e2)):
                    continue                         # age-restricted too: the next one
                raise
            STAND_IN[vid] = alt
            try:
                with open(STAND_FILE, "a") as f:
                    f.write(vid + "\n")
            except OSError:
                pass
            log(f"{vid}: playing it from {alt}" + (f" (someone else's version: {TITLES.get(alt, '').strip()[:80]})"
                                                    if COVER_RE.search(TITLES.get(alt, "")) else ""))
            RESOLVED[(vid, fmt)] = hit
            return hit
        raise RuntimeError("YouTube only plays this one to accounts confirmed as adults, "
                           "and there's no other upload of it") from e


def _resolve(vid, fmt):
    """Ask YouTube where the audio file is (the quick way: well under a second; the full way:
    ~2 s). Remembered for 3 hours."""
    key = (vid, fmt)
    hit = RESOLVED.get(key)
    if hit and time.time() - hit[0] < RESOLVE_TTL:
        return hit
    with lock_for("r" + vid + fmt):
        hit = RESOLVED.get(key)
        if hit and time.time() - hit[0] < RESOLVE_TTL:
            return hit
        if time.time() - PLAYLIST_ONLY.get(key, 0) < RESOLVE_TTL:
            raise RuntimeError("only a streaming playlist")
        t0 = time.time()
        way = "quick"
        try:
            if time.time() < QUICK_OFF[0] or has_cookies():    # (the quick way can't sign in: YouTube bot-checks it)
                raise RuntimeError("skipped")
            info = ydl_info(fmt, True, f"https://music.youtube.com/watch?v={vid}")
            if info.get("protocol") != "https" or not info.get("url"):
                raise RuntimeError(f"no plain audio file the quick way (format {info.get('format_id')}, {info.get('protocol')})")
        except Exception as e:
            way = "full"
            if "not a bot" in str(e):     # YouTube won't take the quick way for now: don't waste time on it
                was_on = time.time() >= QUICK_OFF[0]
                QUICK_OFF[0] = time.time() + 3600
                if was_on:
                    log(f"{vid}: YouTube asked the quick way to prove it's not a bot; using the full way for an hour")
            elif str(e) != "skipped":
                log(f"{vid}: yt-dlp couldn't find it the quick way ({time.time() - t0:.1f}s): {str(e)[:300]}")
            try:
                info = ydl_info(fmt, False, full_url(vid))
                if info.get("protocol") != "https" or not info.get("url"):
                    raise RuntimeError(f"no plain audio file (format {info.get('format_id')}, {info.get('protocol')})")
                studio_result(True)
                PAGE_FAILS[0] = 0
            except Exception as e:
                if AGE_RE.search(str(e)):        # just this video: resolve() plays another upload of it
                    raise
                studio_result(False)
                if SKIP_PAGE[0] and has_cookies():
                    PAGE_FAILS[0] += 1
                    if PAGE_FAILS[0] >= 2:       # (twice in a row: not just one song that's unavailable)
                        SKIP_PAGE[0] = False
                        log(f"{vid}: lookups without YouTube's watch page failed twice in a row: "
                            "Waltz fetches the page again from now on")
                if not POT_UP[0] or first_clients() == PO_CLIENTS:
                    why = "" if has_cookies() or POT_UP[0] else ", no PO token helper yet"
                    log(f"{vid}: yt-dlp couldn't find it ({time.time() - t0:.1f}s{why}): {str(e)[:300]}")
                    raise
                # the first app alone didn't work: ask as all of yt-dlp's apps
                log(f"{vid}: asking as {', '.join(first_clients())} didn't work ({time.time() - t0:.1f}s): {str(e)[:150]}")
                way = "full (all apps)"
                try:
                    info = ydl_info(fmt, "po_all", full_url(vid))
                except Exception as e2:
                    log(f"{vid}: yt-dlp couldn't find it ({time.time() - t0:.1f}s): {str(e2)[:300]}")
                    raise
        proto = info.get("protocol") or ""
        held = (info.get("available_at") or 0) - time.time()
        if held > 0 and info.get("url"):
            # YouTube holds the audio link back for as long as the ad before the video would play,
            # and refuses it (403) until then. Waltz now waits for that instead of being refused.
            if len(AVAILABLE_AT) > 400:
                AVAILABLE_AT.clear()
            AVAILABLE_AT[info["url"]] = info["available_at"]
        pot = "" if way == "quick" else (", signed in" if has_cookies() else ", with a PO token" if POT_UP[0] else ", no PO token helper yet")
        log(f"found {vid} on YouTube in {time.time() - t0:.1f}s (format {info.get('format_id')}{' ' + repr(info.get('format_note')) if way != 'quick' and info.get('format_note') else ''}, {proto or '?'}, the {way} way{pot})"
            + (f"; YouTube holds it back {held:.0f}s more, for an ad" if held > 0 else ""))
        if not info.get("url"):
            raise RuntimeError("no audio link")
        if proto != "https":
            PLAYLIST_ONLY[key] = time.time()
            # a streaming playlist, not a file: it can't be passed through in pieces. Say so, so
            # it goes straight to yt-dlp's download instead of failing a few times first.
            raise RuntimeError(f"only a streaming playlist ({proto})")
        hit = (time.time(), info["url"], dict(info.get("http_headers") or {}))
        if len(RESOLVED) > 400:
            RESOLVED.clear()
        RESOLVED[key] = hit
        return hit


# ---- PO tokens ----
# YouTube's own apps prove they're genuine with a "PO token" (proof of origin), made by a security
# check that runs in the app. Without one, YouTube bot-checks Waltz ("Sign in to confirm you're not a
# bot") and refuses some audio links (403). The free bgutil helper runs that same check on this PC and
# hands yt-dlp real tokens: its yt-dlp plugin (bgutil-ytdlp-pot-provider, in requirements.txt) asks a
# small helper program at 127.0.0.1:4416. Waltz sets the helper up by itself, with the Deno that
# yt-dlp already uses, and starts it. If anything here fails, Waltz carries on as before.
POT_DIR = DATA / "pot"
POT_PORT = 4416
POT_UP = [False]
# The full way asks as yt-dlp's usual apps plus YouTube's mobile site (with a PO token). (Asking as
# the mobile site alone was tried in 2.46: YouTube gave it no plain audio file for any song.)
PO_CLIENTS = ["default", "mweb"]
PO_FIRST = PO_CLIENTS
POT_ZIP = "https://codeload.github.com/Brainicism/bgutil-ytdlp-pot-provider/zip/refs/tags/{v}"


def find_deno():
    import glob
    import shutil
    home, local = os.path.expanduser("~"), os.environ.get("LOCALAPPDATA", "")
    for c in (os.environ.get("WALTZ_DENO"), shutil.which("deno"),
              os.path.join(home, ".deno", "bin", "deno.exe"), os.path.join(home, ".deno", "bin", "deno"),
              os.path.join(local, "Microsoft", "WinGet", "Links", "deno.exe"),
              *sorted(glob.glob(os.path.join(local, "Microsoft", "WinGet", "Packages", "DenoLand.Deno*", "deno.exe")))):
        if c and os.path.isfile(c):
            return c
    return None


def pot_ping():
    try:
        return requests.get(f"http://127.0.0.1:{POT_PORT}/ping", timeout=2).json().get("version")
    except Exception:
        return None


def pot_setup(version, deno):
    """Downloads the helper (once per version) and installs what it needs. Returns its server folder."""
    import io
    import shutil
    import subprocess
    import zipfile
    home = POT_DIR / version
    server = home / "server"
    if (home / "ready").exists():
        return server
    log(f"PO tokens: setting up the helper {version} (once, about a minute)")
    shutil.rmtree(home, ignore_errors=True)
    home.mkdir(parents=True, exist_ok=True)
    r = requests.get(POT_ZIP.format(v=version), timeout=60)
    r.raise_for_status()
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        for info in z.infolist():
            rel = info.filename.split("/", 1)[1] if "/" in info.filename else ""
            if not rel or info.is_dir() or ".." in rel.split("/"):
                continue
            dest = home.joinpath(*rel.split("/"))
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(z.read(info))
    flags = 0x08000000 if sys.platform == "win32" else 0      # no console window
    r = subprocess.run([deno, "install", "--allow-scripts=npm:canvas", "--frozen"], cwd=server,
                       capture_output=True, text=True, timeout=900, creationflags=flags)
    if r.returncode != 0 or not (server / "node_modules").exists():
        raise RuntimeError("deno install failed: " + (r.stderr or r.stdout or "")[-400:].replace("\n", " "))
    (home / "ready").write_text("ok")
    return server


def pot_start(server, deno, version):
    import subprocess
    flags = (0x08000000 | 0x00000200) if sys.platform == "win32" else 0      # no window, own process group
    out = open(POT_DIR / "helper.log", "ab")
    p = subprocess.Popen([deno, "run", "--allow-env", "--allow-net", "--allow-ffi=.", "--allow-read=.",
                          "../src/main.ts", "-p", str(POT_PORT)], cwd=server / "node_modules",
                         stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, creationflags=flags)
    (POT_DIR / "pid.txt").write_text(str(p.pid))
    for _ in range(60):
        time.sleep(1)
        if pot_ping() == version:
            return True
        if p.poll() is not None:
            break
    tail = (POT_DIR / "helper.log").read_bytes()[-400:].decode("utf-8", "replace").replace("\n", " ")
    raise RuntimeError(f"the helper didn't start: {tail}")


def pot_stop_old():
    """A helper left running by an earlier Waltz (another version): stop it."""
    import subprocess
    try:
        pid = int((POT_DIR / "pid.txt").read_text())
    except (OSError, ValueError):
        return
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=0x08000000)
    else:
        try:
            os.kill(pid, 15)
        except OSError:
            pass
    time.sleep(2)


def pot_keeper():
    """Sets up the PO token helper and keeps it running (checks every minute)."""
    try:
        from importlib.metadata import version as pkg_version
        version = pkg_version("bgutil-ytdlp-pot-provider")
    except Exception:
        log("PO tokens: the yt-dlp plugin isn't installed yet (it will be after the next restart)")
        return
    deno = find_deno()
    if not deno:
        log("PO tokens: Deno wasn't found, so there's no helper (run start.bat once to install Deno)")
        return
    POT_DIR.mkdir(parents=True, exist_ok=True)
    fails = 0
    while fails < 5:
        try:
            running = pot_ping()
            if running != version:
                if running:
                    pot_stop_old()
                server = pot_setup(version, deno)
                pot_start(server, deno, version)
                log(f"PO tokens: the helper is running ({version})")
            elif not POT_UP[0]:
                log(f"PO tokens: the helper is running ({version})")
            POT_UP[0] = True
            fails = 0
            time.sleep(60)
        except Exception as e:
            POT_UP[0] = False
            fails += 1
            log(f"PO tokens: {str(e)[:400]}" + (" - trying again in 5 minutes" if fails < 5 else " - giving up until Waltz restarts"))
            time.sleep(300)
    POT_UP[0] = False


# ---- iPhone-friendly AAC files ----
# YouTube's AAC audio comes as a "fragmented" MP4: dozens of small pieces, with nothing at the start
# saying how long the song is. An iPhone then reads the whole file before it plays a note (21 s for a
# song, over a slow link). Re-packed as a normal MP4 with its index at the front ("faststart"), the
# phone knows everything from the first few KB. Re-packing only moves bytes around (no quality loss)
# and takes well under a second.
def is_fragmented(path):
    try:
        with open(path, "rb") as f:
            return b"moof" in f.read(4 * 1024 * 1024)
    except OSError:
        return False


def make_faststart(src, dst, tag=None):
    """Copies the AAC audio of `src` into a normal MP4 (index first) at `dst`."""
    import av
    with av.open(str(src)) as i, av.open(str(dst), "w", format="mp4", options={"movflags": "+faststart"}) as o:
        if tag:
            o.metadata["comment"] = tag
        a = i.streams.audio[0]
        out = o.add_stream_from_template(a)
        for pkt in i.demux(a):
            if pkt.dts is None:
                continue
            pkt.stream = out
            o.mux(pkt)


# ---- every song at the same loudness (for the iPhone) ----
# YouTube keeps songs as loud as they were made: most pop is mastered very loud (around -8 LUFS),
# and YouTube's own player, like Spotify and Apple Music, turns each one down as it plays. A web app
# on an iPhone can't change its own volume, so the PC does it instead: it measures the song once
# (the way loudness is measured for TV and streaming, ITU-R BS.1770) and saves it at Apple Music's
# loudness. Loud songs are turned down; quiet ones are turned up only as far as they go without
# distorting. (That needs the sound made again, at a higher bit rate than YouTube's so it sounds the
# same; it takes a second or two, once per song.)
LOUD_TARGET = float(os.environ.get("WALTZ_LOUDNESS", -16))   # LUFS (Apple Music's Sound Check: -16)
EVEN_TAG = "waltz-even"
_even_seen: dict = {}
_kweights: dict = {}


def _kweight(n, rate):
    """BS.1770's K-weighting (a high shelf and a low cut) as power weights for an n-point rfft,
    with Parseval's doubling, so (|X|² · w).sum() is the filtered block's mean square."""
    import numpy as np
    if (n, rate) not in _kweights:
        def resp(b, a, z):
            return (b[0] + b[1] * z + b[2] * z * z) / (a[0] + a[1] * z + a[2] * z * z)
        z = np.exp(-1j * np.linspace(0, np.pi, n // 2 + 1))
        h = resp([1.53512485958697, -2.69169618940638, 1.19839281085285], [1.0, -1.69065929318241, 0.73248077421585], z) \
            * resp([1.0, -2.0, 1.0], [1.0, -1.99004745483398, 0.99007225036621], z)
        w = np.abs(h) ** 2 * 2
        w[0] /= 2
        w[-1] /= 2
        _kweights[(n, rate)] = w / (n * n)
    return _kweights[(n, rate)]


def loudness(path):
    """(integrated loudness in LUFS, peak in dBFS) of a song file, or (None, peak) if it's silent."""
    import av
    import numpy as np
    rate, hop = 48000, 4800                      # (the coefficients above are for 48 kHz)
    w = _kweight(hop, rate)
    subs, peak, rest = [], 0.0, np.zeros((0, 2), "float32")

    def take(x):
        nonlocal rest, peak
        x = np.concatenate([rest, x])
        k = len(x) // hop
        if k:
            blocks = x[:k * hop].reshape(k, hop, 2)
            peak = max(peak, float(np.abs(blocks).max()))
            spec = np.abs(np.fft.rfft(blocks, axis=1)) ** 2          # (k, freqs, 2)
            subs.extend((spec * w[None, :, None]).sum((1, 2)))
        rest = x[k * hop:]

    with av.open(str(path)) as c:
        rs = av.AudioResampler(format="flt", layout="stereo", rate=rate)
        for frame in c.decode(c.streams.audio[0]):
            for f in rs.resample(frame):
                take(f.to_ndarray().reshape(-1, 2))
        for f in rs.resample(None):
            take(f.to_ndarray().reshape(-1, 2))
    peak_db = 20 * np.log10(peak + 1e-12)
    if len(subs) < 4:
        return None, peak_db
    s = np.array(subs)
    blocks = np.convolve(s, np.ones(4) / 4, "valid")            # 400 ms blocks, every 100 ms
    lufs = -0.691 + 10 * np.log10(blocks + 1e-15)
    loud = blocks[lufs > -70]                                    # gates: absolute, then relative
    if not len(loud):
        return None, peak_db
    rel = -0.691 + 10 * np.log10(loud.mean()) - 10
    loud = loud[-0.691 + 10 * np.log10(loud) > rel]
    return float(-0.691 + 10 * np.log10(loud.mean())), float(peak_db)


def make_even(src, dst, gain_db, tag):
    """The song made again, `gain_db` louder (or quieter), as an AAC MP4 with its index first."""
    import av
    import numpy as np
    g = np.float32(10 ** (gain_db / 20))
    with av.open(str(src)) as i, av.open(str(dst), "w", format="mp4", options={"movflags": "+faststart"}) as o:
        o.metadata["comment"] = tag
        a = i.streams.audio[0]
        rate = a.codec_context.sample_rate or 44100
        out = o.add_stream("aac", rate=rate)
        out.layout = "stereo"
        out.bit_rate = 192000                     # (YouTube's is 128k: made again, it keeps its sound)
        rs = av.AudioResampler(format="fltp", layout="stereo", rate=rate)

        def put(frames):
            for f in frames:
                x = np.clip(f.to_ndarray() * g, -1, 1).astype("float32")
                nf = av.AudioFrame.from_ndarray(x, format="fltp", layout="stereo")
                nf.sample_rate = rate
                for pkt in out.encode(nf):
                    o.mux(pkt)
        for frame in i.decode(a):
            put(rs.resample(frame))
        put(rs.resample(None))
        for pkt in out.encode(None):
            o.mux(pkt)


def is_even(p):
    """Was this song saved at the even loudness? (Remembered per file and version of it.)"""
    try:
        key = (str(p), p.stat().st_mtime)
    except OSError:
        return False
    if key not in _even_seen:
        try:
            import av
            with av.open(str(p)) as c:
                _even_seen[key] = (c.metadata.get("comment") or "").startswith(EVEN_TAG)
        except Exception:
            _even_seen[key] = False
        if len(_even_seen) > 2000:
            _even_seen.clear()
    return _even_seen.get(key, False)


def even_out(src, final):
    """Saves the song at `final` at the even loudness. False if that couldn't be done."""
    t0 = time.time()
    packed = final.with_name(final.name + ".fix")
    try:
        lufs, peak = loudness(src)
        gain = 0.0 if lufs is None else LOUD_TARGET - lufs
        if gain > 0:                               # quieter than the rest: up, but never past -1 dBFS
            gain = max(0.0, min(gain, -1.0 - peak, 6.0))
        tag = f"{EVEN_TAG} {LOUD_TARGET:g} LUFS, {gain:+.1f} dB"
        if abs(gain) < 0.5:                        # already about right: only re-packed, untouched
            make_faststart(src, packed, tag)
        else:
            make_even(src, packed, gain, tag)
        os.replace(packed, final)
        if src != final:
            src.unlink(missing_ok=True)
        log(f"{final.stem}: volume evened out ({'silent' if lufs is None else f'{lufs:.1f} LUFS'}, "
            f"{gain:+.1f} dB) in {time.time() - t0:.1f}s")
        return True
    except Exception as e:
        packed.unlink(missing_ok=True)
        log(f"{final.stem}: couldn't even out its volume ({str(e)[:150]}), playing it as it is")
        return False


EVEN_NOW_MAX = 7 * 60     # longer than this, and wanted right now: played as it is, evened out after


def song_length(path):
    try:
        import av
        with av.open(str(path)) as c:
            return (c.duration or 0) / 1e6
    except Exception:
        return 0


def even_later(p):
    """Evens out a song the phone is playing as it is, once the PC can (not while it's being sent)."""
    def run():
        for i in range(30):
            time.sleep(15 if i == 0 else 60)
            if not p.exists() or is_even(p):
                return
            with lock_for("fix" + p.name):
                if p.exists() and not is_even(p):
                    even_out(p, p)            # (fails while the file is open: tried again a minute later)
    threading.Thread(target=run, daemon=True).start()


def fix_m4a(src, final):
    """Puts the song at `final`: at the even loudness (iPhone AAC), or else re-packed first if
    it's a fragmented MP4. (Making a song again takes about a second per minute of music, so a long
    piece asked for to play right now starts as it is, and is evened out in the background.)"""
    src, final = Path(src), Path(final)
    later = final.suffix == ".m4a" and getattr(_tl, "hurry", False) and song_length(src) > EVEN_NOW_MAX
    if final.suffix == ".m4a" and not later and even_out(src, final):
        return
    if later:
        log(f"{final.stem}: a long piece, wanted now: playing it as it is, evening out its volume after")
        even_later(final)
    if final.suffix == ".m4a" and is_fragmented(src):
        t0 = time.time()
        packed = final.with_name(final.name + ".fix")
        try:
            make_faststart(src, packed)
            os.replace(packed, final)
            if src != final:
                src.unlink(missing_ok=True)
            log(f"{final.stem}: re-packed for the iPhone in {time.time() - t0:.1f}s")
            return
        except Exception as e:
            packed.unlink(missing_ok=True)
            log(f"{final.stem}: couldn't re-pack it ({str(e)[:150]})")
    if src != final:
        os.replace(src, final)


_checked_m4a: dict = {}


def fix_cached_m4a(p):
    """Songs saved before this fix: re-pack them the first time they're played."""
    try:
        m = p.stat().st_mtime
    except OSError:
        return
    if _checked_m4a.get(p) == m:
        return
    with lock_for("fix" + p.name):
        # (and songs the PC kept from before the even loudness: evened out now)
        if _checked_m4a.get(p) != p.stat().st_mtime and (not is_even(p) or is_fragmented(p)):
            try:
                fix_m4a(p, p)
            except OSError:
                pass                 # in use: next time
        _checked_m4a[p] = p.stat().st_mtime


def _download_same_ydl(vid, fmt, url):
    """YouTube refused Waltz's own fetch: have the yt-dlp that found the link download it, the
    way yt-dlp downloads songs itself, with no second lookup (that alone took 2 to 3 seconds)."""
    y, info = URL_YDL.get(url), URL_INFO.get(url)
    if y is None or info is None:
        return False
    _, ext, _ = FORMATS[fmt]
    out = CACHE / f"{vid}.dl.{info.get('ext') or ext}"
    t0 = time.time()
    seen = []

    def hook(d):          # when the first bytes arrive from YouTube (to see how soon a song can start)
        if not seen and d.get("status") == "downloading" and (d.get("downloaded_bytes") or 0) > 0:
            seen.append(1)
            log(f"{vid}: yt-dlp's first bytes from YouTube after {time.time() - t0:.1f}s")
    try:
        y.add_progress_hook(hook)
    except Exception:
        pass
    try:
        y.dl(str(out), dict(info))
    except Exception as e:
        log(f"{vid}: yt-dlp couldn't download the link it found either ({time.time() - t0:.1f}s): {str(e)[:200]}")
        out.unlink(missing_ok=True)
        return False
    if not out.exists() or out.stat().st_size < 10000:
        out.unlink(missing_ok=True)
        return False
    fix_m4a(out, CACHE / f"{vid}.{ext}")
    log(f"{vid}: downloaded by the yt-dlp that found it in {time.time() - t0:.1f}s")
    return True


def _download_ytdlp(vid, fmt):
    """The old, always-works way: let yt-dlp do everything."""
    fmt_str, ext, _ = FORMATS[fmt]
    opts = {"quiet": True, "no_warnings": True, "noprogress": True, "noplaylist": True, "format": fmt_str,
            "outtmpl": str(CACHE / f"{vid}.dl.%(ext)s")}
    info = None
    first = first_clients()
    tries = ([first] if first == PO_CLIENTS else [first, PO_CLIENTS]) if POT_UP[0] or first != PO_FIRST else [None]
    for clients in tries:
        if clients:
            opts["extractor_args"] = {"youtube": {"player_client": clients}}
        try:
            with yt_dlp.YoutubeDL(with_cookies(opts)) as y:
                info = y.extract_info(full_url(STAND_IN.get(vid) or vid), download=True)
            break
        except Exception:
            if clients is tries[-1]:
                raise
    got = CACHE / f"{vid}.dl.{info.get('ext', ext)}"
    if got.exists():
        fix_m4a(got, CACHE / f"{vid}.{ext}")


def download(vid, fmt):
    fmt_str, ext, _ = FORMATS[fmt]
    p = cached(vid, ext)
    if p:
        return p
    with lock_for(vid + fmt):
        p = cached(vid, ext)
        if p:
            return p
        tmp = CACHE / f"{vid}.{ext}.part"
        url = None
        try:   # fast way: fetch the file straight from the link we already know
            _, url, headers = resolve(vid, fmt)
            first = yt_open(url, headers, 0)
            if first is None:
                if url in DIRECT_REFUSED and _download_same_ydl(vid, fmt, url):
                    prune_cache()
                    return cached(vid, ext)
                raise RuntimeError("no song file")
            want = yt_total(first)
            t_dl = time.time()
            with open(tmp, "wb") as f:
                for chunk in yt_pieces(url, headers, 0, want - 1, first):
                    f.write(chunk)
            size = tmp.stat().st_size
            if size < 10000 or (want and size != want):     # cut off partway: never keep half a song
                raise RuntimeError("incomplete file")
            log(f"{vid}: downloaded straight from YouTube in {time.time() - t_dl:.1f}s ({size / 1e6:.1f} MB)")
            fix_m4a(tmp, CACHE / f"{vid}.{ext}")
        except Exception as e:
            if AGE_RE.search(str(e)) and not STAND_IN.get(vid):
                log(f"{vid}: can't get it: {e}")
                raise
            log(f"{vid}: fast download failed ({e}), using yt-dlp")
            tmp.unlink(missing_ok=True)
            RESOLVED.pop((vid, fmt), None)
            t0 = time.time()
            f = FAILED.get(vid)
            if f and time.time() - f[0] < 60 and f[2:] == ("all",):
                raise RuntimeError(f[1])            # both ways failed just now: don't ask YouTube again yet
            if AGE_RE.search(str(e)) and not STAND_IN.get(vid):
                raise                               # yt-dlp would be refused the same way
            try:
                _download_ytdlp(vid, fmt)
            except Exception as e2:
                log(f"{vid}: yt-dlp's own download failed too ({time.time() - t0:.1f}s): {str(e2)[:300]}")
                note_limit(e2)
                FAILED[vid] = (time.time(), str(e2)[:300], "all")
                raise
            log(f"{vid}: yt-dlp downloaded it in {time.time() - t0:.1f}s")
        prune_cache()
        return cached(vid, ext)


# ======================= get songs ready ahead of time =======================
pf_queue: "queue.LifoQueue[tuple[str, str]]" = queue.LifoQueue()   # newest first: what you just looked at
pf_waiting: set = set()
pf_guard = threading.Lock()


def queue_prefetch(ids, fmt="opus"):
    if fmt not in FORMATS:
        return
    with pf_guard:
        for vid in ids:
            if ID_RE.match(vid) and (vid, fmt) not in pf_waiting and not cached(vid, FORMATS[fmt][1]) \
                    and len(pf_waiting) < 40:
                pf_waiting.add((vid, fmt))
                pf_queue.put((vid, fmt))


def pf_worker():
    background_thread()
    while True:
        vid, fmt = pf_queue.get()
        wait_for_foreground()
        if not cached(vid, FORMATS[fmt][1]) and not pace_background():
            with pf_guard:
                pf_waiting.discard((vid, fmt))
            continue
        try:
            download(vid, fmt)
        except Exception:
            pass
        finally:
            with pf_guard:
                pf_waiting.discard((vid, fmt))


for _ in range(2):
    threading.Thread(target=pf_worker, daemon=True).start()

# A second, lighter queue: only find the audio links (no download), for songs you might tap soon.
# The song you tap comes first: while it's being found, the background work (getting the next
# songs and search results ready) waits instead of competing with it for the PC and the network.
FG = [0.0]


def foreground(secs=6):
    FG[0] = max(FG[0], time.time() + secs)
    _bg_last[0] = max(_bg_last[0], time.time())      # background work waits BG_GAP after this too


# Getting songs ready in the background goes one song at a time, at most one every 10 seconds
# (counted from the last song you tapped, too). Nobody changes songs every second, and a burst
# of lookups is what makes YouTube take the PC for a bot.
BG_GAP = float(os.environ.get("WALTZ_BG_GAP", 10))
_bg_lock = threading.Lock()
_bg_last = [0.0]


def needs_lookup(vid, fmt):
    hit = RESOLVED.get((vid, fmt))
    return not (hit and time.time() - hit[0] < RESOLVE_TTL)


BG_PER_HOUR = int(os.environ.get("WALTZ_BG_PER_HOUR", "120"))
_bg_times: list = []


def bg_budget():
    """Songs looked up ahead of time (not the ones you tap) stay under BG_PER_HOUR an hour, well
    below where YouTube rate-limits an account. True: one more is fine (and it's counted)."""
    now = time.time()
    with _bg_count_lock:
        _bg_times[:] = [t for t in _bg_times if now - t < 3600]
        if len(_bg_times) >= BG_PER_HOUR:
            if not _bg_full[0]:
                _bg_full[0] = True
                log(f"{BG_PER_HOUR} songs got ready ahead of time in the last hour: no more for now "
                    "(so YouTube doesn't limit the account). Songs you tap still play")
            return False
        _bg_full[0] = False
        _bg_times.append(now)
        return True


_bg_count_lock = threading.Lock()
_bg_full = [False]


def pace_background(budget=True):
    """Waits for this background lookup's turn. False: skip it, too many this hour."""
    if budget and not bg_budget():
        return False
    with _bg_lock:
        while True:
            wait_for_foreground()
            # (signed in, YouTube doesn't bot-check lookups, so they can come a bit closer together)
            left = _bg_last[0] + (min(BG_GAP, 5) if has_cookies() else BG_GAP) - time.time()
            if left <= 0:
                break
            time.sleep(min(left, 1))
        _bg_last[0] = time.time()
    return True


def wait_for_foreground():
    while time.time() < FG[0]:
        time.sleep(0.25)


rs_queue: "queue.LifoQueue[tuple[str, str]]" = queue.LifoQueue()
rs_waiting: set = set()


def queue_resolve(ids, fmt="opus"):
    if fmt not in FORMATS:
        return
    with pf_guard:
        for vid in ids:
            head = HEADS.get((vid, fmt))
            if ID_RE.match(vid) and (vid, fmt) not in rs_waiting and not cached(vid, FORMATS[fmt][1]) \
                    and not (head and time.time() - head[2] < RESOLVE_TTL - 600) and len(rs_waiting) < 40:
                rs_waiting.add((vid, fmt))
                rs_queue.put((vid, fmt))


def rs_worker():
    background_thread()
    while True:
        vid, fmt = rs_queue.get()
        wait_for_foreground()
        if needs_lookup(vid, fmt) and not cached(vid, FORMATS[fmt][1]) and not pace_background():
            with pf_guard:
                rs_waiting.discard((vid, fmt))
            continue
        try:
            if fmt == "aac":
                resolve(vid, fmt)      # an iPhone gets AAC songs whole, never from a saved start
            else:
                fetch_head(vid, fmt)
        except Exception:
            pass
        finally:
            with pf_guard:
                rs_waiting.discard((vid, fmt))


for _ in range(3):
    threading.Thread(target=rs_worker, daemon=True).start()


@app.post("/api/prefetch")
def prefetch():
    body = request.get_json(silent=True) or {}
    ids = [x for x in body.get("ids", []) if isinstance(x, str)][:12]
    fmt = body.get("f", "opus")
    if body.get("now") and ids and fmt in FORMATS and ID_RE.match(ids[0]):
        # a finger just touched this song: find its link right away, ahead of the queue
        foreground()
        def job(vid=ids[0]):
            if fmt == "aac":
                _tl.hurry = True               # (it's about to play: see fix_m4a)
                return _quiet(download, vid, fmt)
            try:
                fetch_head(vid, fmt)
            except Exception:
                keep_copy(vid, fmt)        # YouTube refused the start: have yt-dlp get it, ready to send as it grows
        threading.Thread(target=job, daemon=True).start()
        return jsonify(ok=True)
    if body.get("links"):
        queue_resolve(ids, fmt)
    else:
        queue_prefetch(ids, fmt)
    return jsonify(ok=True)


def _quiet(fn, *a):
    try:
        fn(*a)
    except Exception:
        pass


@app.post("/api/done/<vid>")
def done(vid):
    """The phone has saved this song for good, so the PC doesn't need its copy any more."""
    if not ID_RE.match(vid):
        abort(404)
    with lock_for(vid + "opus"), lock_for(vid + "aac"):
        for f in (CACHE / f"{vid}.webm", CACHE / f"{vid}.m4a", IMGS / f"b2_{vid}.webp",
                  IMGS / f"b_{vid}.none", LYRICS / f"{vid}.json"):
            try:
                f.unlink(missing_ok=True)
            except OSError:
                pass        # still being sent or evened out (Windows): the cache tidy-up takes it later
    u = request.args.get("u", "")
    if u and urlparse(u).hostname in IMG_HOSTS:
        art_path(u).unlink(missing_ok=True)
    return jsonify(ok=True)


@app.get("/api/audio/<vid>")
def audio(vid):
    """Every ask from the phone for a song's sound, and how it was answered, goes in the log
    (only the first few per song, so the log stays readable)."""
    t0 = time.time()
    request.environ["waltz.how"] = "?"
    resp = _audio(vid)
    n = AUDIO_ASKS[vid] = AUDIO_ASKS.get(vid, 0) + 1
    if len(AUDIO_ASKS) > 200:
        AUDIO_ASKS.clear()
    if n <= 6:
        status = getattr(resp, "status_code", None) or (resp[1] if isinstance(resp, tuple) else "?")
        log(f"{vid}: phone asked for {request.headers.get('Range') or 'all of it'} -> {request.environ['waltz.how']}, "
            f"answered in {time.time() - t0:.1f}s ({status})")
    return resp


AUDIO_ASKS: dict = {}


def _audio(vid):
    last_audio[0] = time.time()
    fmt = request.args.get("f", "opus")
    if not ID_RE.match(vid) or fmt not in FORMATS:
        abort(404)
    p = cached(vid, FORMATS[fmt][1])
    _tl.hurry = not request.args.get("next")
    if not p and request.args.get("next"):
        _tl.bg = True                    # (looked up signed out, see in_background)
        pace_background(budget=False)    # the phone getting the next song ready: the slow lane
        p = cached(vid, FORMATS[fmt][1])
    elif not p:
        foreground()
    if not p and request.args.get("whole"):
        # streaming it broke off on the phone: get the whole file (yt-dlp if need be), then send it
        log(f"{vid}: getting the whole file first (streaming it didn't work)")
        request.environ["waltz.how"] = "downloaded whole first (asked by the phone)"
        try:
            p = download(vid, fmt)
        except Exception as e:
            log(f"{vid}: couldn't download it either: {e}")
            return jsonify(error=str(e)[:300]), 502
    if not p and fmt == "aac":
        # (an iPhone would read a passed-through AAC file to the end before playing: getting it
        # whole and re-packed first is much quicker. YouTube hands over a song in about a second.)
        request.environ["waltz.how"] = "downloaded and re-packed first"
        try:
            p = download(vid, fmt)
        except Exception as e:
            log(f"{vid}: couldn't get it at all: {str(e)[:300]}")
            return jsonify(error=str(e)[:300]), 502
    if not p:
        head = HEADS.get((vid, fmt))
        if head and time.time() - head[2] < RESOLVE_TTL:
            resp = serve_with_head(vid, fmt, head)        # the start is already here: instant
            if resp is not None:
                request.environ["waltz.how"] = "from the start the PC had ready"
                return resp
        # Not on the PC yet: pass YouTube's file straight through while it downloads,
        # so the song starts after the first few KB instead of after the whole file.
        try:
            resp = stream_through(vid, fmt)
            if resp is not None:
                if request.environ.get("waltz.how", "?") == "?":
                    request.environ["waltz.how"] = "passed through from YouTube"
                return resp
        except Exception as e:
            log(f"{vid}: couldn't stream it from YouTube: {e}")
        try:
            request.environ["waltz.how"] = "downloaded whole first"
            p = download(vid, fmt)
        except Exception as e:
            log(f"{vid}: couldn't get it at all: {str(e)[:300]}")
            return jsonify(error=str(e)[:300]), 502
    if not p:
        log(f"{vid}: couldn't get it at all (no file)")
        abort(502)
    if p.suffix == ".m4a":
        fix_cached_m4a(p)
    os.utime(p)
    if request.environ["waltz.how"] == "?":
        request.environ["waltz.how"] = "from the PC's saved copy"
    resp = send_file(p, mimetype=FORMATS[fmt][2], conditional=True)
    if p.suffix == ".m4a":       # (the phone then knows whether its saved copy is at the even loudness)
        resp.headers["X-Waltz-Volume"] = "even" if is_even(p) else "as-is"
    return resp


bg_downloads: set = set()


def keep_copy(vid, fmt):
    """Download the whole song in the background (once), for seeking and next time."""
    key = (vid, fmt)
    if key in bg_downloads or cached(vid, FORMATS[fmt][1]):
        return
    bg_downloads.add(key)

    def run():
        try:
            download(vid, fmt)
        except Exception:
            pass
        finally:
            bg_downloads.discard(key)
            HEADS.pop(key, None)
    threading.Thread(target=run, daemon=True).start()


# ======================= beat pulses =======================
# The phone makes the artwork pulse and hit with the music. Working that out takes a few seconds
# per song, so the PC does it once (from its copy of the song) and keeps the result.
PULSE = DATA / "pulse5"   # (5: hit strengths follow how loud each hit is; older versions' folders are removed)
PULSE_FPS = 30
pulse_jobs: set = set()
pulse_pool = ThreadPoolExecutor(max_workers=1)


def song_samples(path, sr):
    """The song as mono floats at sample rate sr."""
    import av
    import numpy as np
    out = []
    with av.open(str(path)) as c:
        rs = av.AudioResampler(format="flt", layout="mono", rate=sr)
        for frame in c.decode(c.streams.audio[0]):
            for f in rs.resample(frame):
                out.append(f.to_ndarray().reshape(-1))
        for f in rs.resample(None):
            out.append(f.to_ndarray().reshape(-1))
    return np.concatenate(out) if out else np.zeros(0, "float32")


def pick_hits(onset, share, energy, min_share, min_gap):
    """Peaks of an onset curve that stand out from what's around them, in a band that really has
    sound in it. Strengths are compared with the song's usual hit, so steady beats look the same."""
    import numpy as np
    strong = np.percentile(energy, 95) or 1
    pad = np.pad(onset, 15, mode="edge")
    local = np.median(np.lib.stride_tricks.sliding_window_view(pad, 31), axis=1)
    found, last = [], -99
    for i in range(1, len(onset) - 2):
        v = onset[i]
        if (v >= onset[i - 1] and v > onset[i + 1] and v > local[i] + 0.2 and v > 0.3 and i - last >= min_gap
                and share[i + 1] > min_share and energy[i + 1] > 0.15 * strong):
            found.append((i, v)); last = i
    if not found:
        return []
    # how hard each hit is: its loudness next to the song's biggest hits (half as loud: half as strong)
    amp = np.sqrt(np.array([energy[min(i + 1, len(energy) - 1)] for i, _ in found]))
    top = float(np.percentile(amp, 95)) or 1
    return [[i, max(1, int(min(1.0, a / top) * 99))] for (i, _), a in zip(found, amp)]


def pick_accents(flux, db, loud):
    """Aggressive notes: attacks that hit much harder than this song's usual ones, and suddenly get
    louder (a forceful chord, a slammed note, a hit in the orchestra), whatever instrument plays."""
    import numpy as np
    onset = flux / (np.percentile(flux, 99) or 1)
    pad = np.pad(onset, 15, mode="edge")
    local = np.median(np.lib.stride_tricks.sliding_window_view(pad, 31), axis=1)
    peaks = [i for i in range(6, len(onset) - 3)
             if onset[i] >= onset[i - 1] and onset[i] > onset[i + 1] and onset[i] > local[i] + 0.15]
    if not peaks:
        return []
    bar = np.percentile([onset[i] for i in peaks], 65)            # the hardest third of attacks...
    out, last = [], -99
    for i in peaks:
        jump = db[i + 1:i + 4].max() - db[i - 6:i].min()          # ...that make it suddenly louder...
        if onset[i] >= bar and jump >= 4 and loud[i + 1] >= 0.5 and i - last >= 6:   # ...and are loud
            out.append([i, 10 ** (db[i + 1:i + 4].max() / 20)]); last = i
    if not out:
        return []
    top = float(np.percentile([a for _, a in out], 95)) or 1     # strength: how loud, next to the loudest ones
    return [[i, max(1, int(min(1.0, a / top) * 99))] for i, a in out]


def pulse_data(path):
    """Loudness (for the artwork's swell), bass hits (its impacts: kick drums, bass drops) and
    hi-hat ticks (a lighter shimmer). Each is found in its own band, so cymbals don't count as
    bass and the bass doesn't count as hi-hats."""
    import numpy as np
    sr, fps, n = 22050, PULSE_FPS, 2048      # high enough to hear hi-hats (up to 11 kHz)
    x = song_samples(path, sr).astype("float32")
    hop = sr / fps
    count = int((len(x) - n) / hop)
    if count < fps:
        return {"fps": fps, "e": [], "h": []}
    window = np.hanning(n).astype("float32")
    e, low_flux, low_e, all_e, hi_flux, hi_e, all_flux = (np.zeros(count) for _ in range(7))
    hi_band = slice(int(6000 / (sr / n)), n // 2)                    # 6-11 kHz: hi-hats, shakers
    prev = prev_hi = prev_all = None
    for a in range(0, count, 2048):     # in blocks, to keep memory small
        starts = (np.arange(a, min(count, a + 2048)) * hop).astype(int)
        frames = x[starts[:, None] + np.arange(n)]
        e[a:a + len(starts)] = np.sqrt((frames ** 2).mean(1))
        power = np.abs(np.fft.rfft(frames * window, axis=1)) ** 2
        bass = np.log1p(1e4 * power[:, 2:13])                 # ~20-140 Hz: kick drums, bass
        before = np.vstack([prev if prev is not None else bass[:1], bass[:-1]])
        low_flux[a:a + len(starts)] = np.maximum(0, bass - before).sum(1)
        low_e[a:a + len(starts)] = power[:, 2:13].sum(1)
        all_e[a:a + len(starts)] = power[:, 2:].sum(1)
        high = np.log1p(1e4 * power[:, hi_band])
        hi_before = np.vstack([prev_hi if prev is not None else high[:1], high[:-1]])
        hi_flux[a:a + len(starts)] = np.maximum(0, high - hi_before).mean(1)
        hi_e[a:a + len(starts)] = power[:, hi_band].sum(1)
        whole = np.log1p(1e4 * power[:, 2:])
        w_before = np.vstack([prev_all if prev is not None else whole[:1], whole[:-1]])
        all_flux[a:a + len(starts)] = np.maximum(0, whole - w_before).mean(1)
        prev, prev_hi, prev_all = bass[-1:], high[-1:], whole[-1:]
    db = 20 * np.log10(e + 1e-6)
    lo, hi = np.percentile(db, 10), np.percentile(db, 99)
    loud = np.clip((db - lo) / max(hi - lo, 1e-3), 0, 1)

    hits = pick_hits(low_flux / (np.percentile(low_flux, 99) or 1), low_e / (all_e + 1e-9), low_e, 0.2, 5)
    ticks = pick_hits(hi_flux / (np.percentile(hi_flux, 99) or 1), hi_e / (all_e + 1e-9), hi_e, 0.01, 3)
    accents = pick_accents(all_flux, db, loud)
    # lag: a frame is measured over its whole length, so its sound is centred a little later
    return {"fps": fps, "lag": round(n / 2 / sr, 3), "e": [int(v * 99) for v in loud], "h": hits, "t": ticks, "a": accents}


def make_pulse(vid, path):
    try:
        d = pulse_data(path)
        PULSE.mkdir(exist_ok=True)
        tmp = PULSE / f"{vid}.tmp"
        tmp.write_text(json.dumps(d, separators=(",", ":")))
        os.replace(tmp, PULSE / f"{vid}.json")
    except Exception as e:
        log(f"beat pulses failed for {vid}: {e}")
        PULSE.mkdir(exist_ok=True)
        (PULSE / f"{vid}.json").write_text('{"fps":30,"e":[],"h":[]}')
    finally:
        pulse_jobs.discard(vid)


@app.get("/api/pulse/<vid>")
def pulse(vid):
    if not ID_RE.match(vid):
        abort(404)
    done = PULSE / f"{vid}.json"
    if done.exists():
        r = make_response(done.read_bytes())
        r.headers["Content-Type"] = "application/json"
        r.headers["Cache-Control"] = "private, max-age=31536000"
        return r
    src = cached(vid, "webm") or cached(vid, "m4a")
    if not src:
        # the PC needs the whole song first: in the format the phone plays, so it's the same download
        # (it used to always get an Opus copy, a second lookup and download for an iPhone's AAC songs)
        f = request.args.get("f", "opus")
        keep_copy(vid, f if f in FORMATS else "opus")
    else:
        if vid not in pulse_jobs:
            pulse_jobs.add(vid)
            pulse_pool.submit(make_pulse, vid, src)
    return jsonify(wait=True), 202


# ======================= Waltz Wrapped =======================
# Every play is written down for good in data/plays.jsonl (the library keeps only the last few
# thousand, for "On repeat"), with the song's name, so Wrapped can look back over a whole year:
# your top songs and artists, how long you listened, when, and what kind of listener you are.
DIARY = DATA / "plays.jsonl"
diary_lock = threading.Lock()
_diary_keys = None
ARTIST_SPLIT = re.compile(r"\s*(?:,(?!\s*the\b)|&|\s+x\s+|\bfeat\.?\s|\bft\.?\s|\bwith\s)\s*", re.I)


def main_artist(a):
    return (ARTIST_SPLIT.split(a or "")[0] or "").strip()


def diary_read():
    out = []
    try:
        with open(DIARY, encoding="utf-8") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if isinstance(e, dict) and isinstance(e.get("id"), str) and isinstance(e.get("at"), (int, float)):
                    out.append(e)
    except OSError:
        pass
    return out


def diary_add(lib):
    """Write down plays the diary doesn't have yet (from any device's library)."""
    global _diary_keys
    plays = [(e[0], int(e[1])) for e in lib.get("log") or []
             if isinstance(e, list) and len(e) == 2 and isinstance(e[0], str) and isinstance(e[1], (int, float))]
    if not plays:
        return
    with diary_lock:
        if _diary_keys is None:
            _diary_keys = {(e["id"], int(e["at"])) for e in diary_read()}
        new = sorted({p for p in plays if p not in _diary_keys}, key=lambda p: p[1])
        if not new:
            return
        known = {}
        for t in (lib.get("recent") or []) + (lib.get("liked") or []) + \
                [t for p in lib.get("playlists") or [] if isinstance(p, dict) for t in p.get("tracks") or []]:
            if isinstance(t, dict) and t.get("id") and t.get("title"):
                known.setdefault(t["id"], t)
        with open(DIARY, "a", encoding="utf-8") as f:
            for vid, at in new:
                t = known.get(vid) or {}
                f.write(json.dumps({"id": vid, "at": at, "title": t.get("title") or "", "artist": t.get("artist") or "",
                                    "art": t.get("art") or "", "dur": int(t.get("duration") or 0)}, ensure_ascii=False) + "\n")
                _diary_keys.add((vid, at))


LISTENERS = {   # what kind of listener you are
    "owl": ("The Night Owl", "🦉", "Your music comes alive after dark: {night}% of your plays were between 10 pm and 5 am."),
    "bird": ("The Early Bird", "🌅", "You start the day with music: {morning}% of your plays were before noon."),
    "loyal": ("The Loyalist", "🔁", "When you love a song, you really love it: “{top}” was {share}% of everything you played."),
    "explorer": ("The Explorer", "🧭", "Always after something new: {songs} different songs from {artists} artists."),
    "hype": ("The Hype Machine", "⚡", "You like it fast: your songs average {bpm} BPM."),
    "dreamer": ("The Daydreamer", "☁️", "You like it slow and easy: your songs average {bpm} BPM."),
    "fan": ("The Superfan", "⭐", "{artist} is your artist: {ashare}% of your plays."),
    "main": ("The Main Character", "🎬", "Every day has a soundtrack, and you pick it: {plays} plays and counting."),
}


def wrapped(span, year, month, tz):
    """Your listening in one year, one month or all time (tz: your time zone, in minutes from UTC)."""
    entries = diary_read()
    meta = {}
    for e in entries:                       # each song's name and picture (the latest that has them)
        if e.get("title"):
            meta[e["id"]] = e
    first_ever = {}
    for e in entries:
        first_ever[e["id"]] = min(first_ever.get(e["id"], e["at"]), e["at"])
    local = lambda at: time.gmtime(at / 1000 + tz * 60)
    years = sorted({local(e["at"]).tm_year for e in entries}, reverse=True)
    picked = []
    for e in entries:
        lt = local(e["at"])
        if e["id"] in meta and (span == "all" or lt.tm_year == year and (span == "year" or lt.tm_mon == month)):
            picked.append((e, lt))
    picked.sort(key=lambda p: p[0]["at"])
    label = "All time" if span == "all" else str(year) if span == "year" else \
        time.strftime("%B", (2000, month, 1, 0, 0, 0, 0, 1, 0)) + f" {year}"
    base = {"span": span, "year": year, "month": month, "label": label, "years": years}
    if len(picked) < 5:
        return {**base, "empty": True, "plays": len(picked)}

    def song(vid, **more):
        m = meta[vid]
        return {"id": vid, "title": m["title"], "artist": m.get("artist") or "", "art": m.get("art") or "",
                "duration": m.get("dur") or 0, **more}

    plays = len(picked)
    secs_ = sum(min(meta[e["id"]].get("dur") or 210, 900) for e, _ in picked)
    by_song = collections.Counter(e["id"] for e, _ in picked)
    by_artist, artist_song = collections.Counter(), {}
    for e, _ in picked:
        a = main_artist(meta[e["id"]].get("artist"))
        if a:
            by_artist[a] += 1
            artist_song.setdefault(a, collections.Counter())[e["id"]] += 1
    top_songs = [song(v, n=n) for v, n in by_song.most_common(5)]
    top_artists = [{"name": a, "n": n, "art": meta[artist_song[a].most_common(1)[0][0]].get("art") or ""}
                   for a, n in by_artist.most_common(5)]
    days = collections.Counter(time.strftime("%Y-%m-%d", lt) for _, lt in picked)
    peak_day, peak_n = max(days.items(), key=lambda d: (d[1], d[0]))
    weekdays = collections.Counter(lt.tm_wday for _, lt in picked)
    weekday = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"][weekdays.most_common(1)[0][0]]
    part = lambda h: "morning" if 5 <= h < 12 else "afternoon" if 12 <= h < 17 else "evening" if 17 <= h < 22 else "night"
    parts = collections.Counter(part(lt.tm_hour) for _, lt in picked)
    share = {k: round(100 * parts.get(k, 0) / plays) for k in ("morning", "afternoon", "evening", "night")}
    hours = collections.Counter(lt.tm_hour for _, lt in picked)
    # longest run of days in a row with music
    ordinals = sorted({int((e["at"] / 1000 + tz * 60) // 86400) for e, _ in picked})
    streak = run = 1
    for a, b in zip(ordinals, ordinals[1:]):
        run = run + 1 if b - a == 1 else 1
        streak = max(streak, run)
    # the song you couldn't stop playing: most plays of one song in one day
    per_day = collections.Counter((e["id"], time.strftime("%Y-%m-%d", lt)) for e, lt in picked)
    (ob_id, ob_day), ob_n = per_day.most_common(1)[0]
    start = picked[0][0]["at"]
    new_songs = sum(1 for v in by_song if first_ever.get(v, 0) >= start) if span != "all" else len(by_song)
    with info_lock:
        bpms = {v: info_view(INFO.get(v) or {}, shared_for(v)).get("bpm") for v in by_song}
    bpms = {v: b for v, b in bpms.items() if b}
    tempo = None
    if bpms and sum(by_song[v] for v in bpms) >= 3:
        avg = round(sum(bpms[v] * by_song[v] for v in bpms) / sum(by_song[v] for v in bpms))
        fast, slow = max(bpms, key=bpms.get), min(bpms, key=bpms.get)
        tempo = {"avg": avg, "songs": len(bpms), "fast": song(fast, bpm=bpms[fast]), "slow": song(slow, bpm=bpms[slow])}
    # what kind of listener: the trait that stands out most
    top_share = round(100 * top_songs[0]["n"] / plays)
    a_share = round(100 * top_artists[0]["n"] / plays) if top_artists else 0
    traits = [("owl", share["night"] / 30), ("bird", share["morning"] / 45),
              ("loyal", top_share / 18 if plays >= 20 else 0),
              ("fan", a_share / 40 if len(by_artist) >= 3 else 0),
              ("explorer", (len(by_song) / plays) / 0.75 if len(by_song) >= 25 else 0)]
    if tempo:
        traits += [("hype", tempo["avg"] / 128 if tempo["avg"] >= 124 else 0),
                   ("dreamer", 92 / tempo["avg"] if tempo["avg"] <= 95 else 0)]
    kind, strength = max(traits, key=lambda t: t[1])
    if strength < 1:
        kind = "main"
    name, emoji, about = LISTENERS[kind]
    about = about.format(night=share["night"], morning=share["morning"], top=top_songs[0]["title"], share=top_share,
                         songs=len(by_song), artists=len(by_artist), bpm=tempo["avg"] if tempo else 0,
                         artist=top_artists[0]["name"] if top_artists else "", ashare=a_share, plays=plays)
    fav = max(share, key=share.get)
    return {**base, "plays": plays, "minutes": round(secs_ / 60), "songs": len(by_song), "artists": len(by_artist),
            "new_songs": new_songs, "top_songs": top_songs, "top_artists": top_artists,
            "first": song(picked[0][0]["id"], at=picked[0][0]["at"]),
            "peak_day": {"date": peak_day, "n": peak_n}, "weekday": weekday, "parts": share, "fav_part": fav,
            "hour": hours.most_common(1)[0][0], "streak": streak, "days": len(days),
            "obsession": song(ob_id, n=ob_n, date=ob_day), "tempo": tempo,
            "type": {"key": kind, "name": name, "emoji": emoji, "about": about}}


@app.get("/api/wrapped")
def wrapped_api():
    now = time.localtime()
    span = request.args.get("span", "year")
    if span not in ("year", "month", "all"):
        span = "year"
    try:
        year = int(request.args.get("y") or now.tm_year)
        month = min(12, max(1, int(request.args.get("m") or now.tm_mon)))
        tz = max(-900, min(900, int(request.args.get("tz") or -time.timezone // 60)))
    except ValueError:
        abort(400)
    return jsonify(wrapped(span, year, month, tz))


# ======================= about a song: BPM, key and fun facts =======================
# The PC measures each song's tempo and key from its copy of it (a few seconds, once), and looks the
# song up on Wikipedia for a few fun facts. All of it is kept in data/songinfo.json.
INFO_FILE = DATA / "songinfo.json"
info_lock = threading.Lock()
try:
    INFO = json.loads(INFO_FILE.read_text("utf-8"))
    if not isinstance(INFO, dict):
        INFO = {}
except Exception:
    INFO = {}
feel_jobs: set = set()
wiki_jobs: set = set()
wiki_tried: dict = {}        # vid -> when Wikipedia couldn't be reached (tried again later)
KEYS = ["C", "C♯", "D", "E♭", "E", "F", "F♯", "G", "A♭", "A", "B♭", "B"]
# how strongly each note of the scale belongs to a major and a minor key (Krumhansl & Kessler)
MAJOR = [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88]
MINOR = [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17]


def info_set(vid, **kw):
    with info_lock:
        INFO[vid] = {**(INFO.get(vid) or {}), **kw}
        tmp = INFO_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(INFO, ensure_ascii=False, separators=(",", ":")), "utf-8")
        os.replace(tmp, INFO_FILE)


# Fun facts for everyone: facts.json, next to this file, comes with Waltz and its updates, so
# everyone who uses this Waltz gets them. Each song in it is found by its video's id, or else
# by its name and artist (a friend may have played another upload of the same song).
SHARED_FILE = BASE / "facts.json"
_shared = {"mtime": None, "by_id": {}, "by_name": {}, "songs": []}
shared_lock = threading.Lock()


def song_key(title, artist):
    # (a name of only symbols or emoji keeps them, rather than becoming "" like every other such name)
    t, a = song_core(title, artist), main_artist(artist)
    return (plain(t) or t.strip().casefold()) + "|" + (plain(a) or a.strip().casefold())


def shared_songs():
    """facts.json's songs (read again whenever the file changes, e.g. after an update)."""
    with shared_lock:
        try:
            m = SHARED_FILE.stat().st_mtime
        except OSError:
            m = 0
        if m != _shared["mtime"]:
            songs = []
            if m:
                try:
                    songs = json.loads(SHARED_FILE.read_text("utf-8")).get("songs") or []
                except Exception as e:
                    log(f"facts.json couldn't be read (is a comma or quote missing?): {e}")
            songs = [x for x in songs if isinstance(x, dict)]
            _shared.update(mtime=m, songs=songs, by_id={x["id"]: x for x in songs if x.get("id")},
                           by_name={song_key(x.get("title"), x.get("artist")): x for x in songs if x.get("title")})
        return _shared


# Another version of a song is often named a little differently: "Imposter Syndrome | Audiotree Live",
# "Sidney Gish- Imposter Syndrome (Slowed Down)" uploaded by someone else, "The Weeknd "Blinding Lights"",
# "@TheWeeknd". Its facts are found anyway: a saved song whose name is a whole part of the title (split at
# | // - : quotes and brackets) and whose artist is in the title or the uploader's name. ("Love Story" is
# not the song "Love": the part must be the name and nothing more.) Classical music: every word of the
# piece's name, composer included, whoever plays it.
TITLE_PARTS = re.compile(r"\s*(?:\||//|\s-|-\s|–|—|:|『|』|「|」|【|】|[()\[\]{}\"“”«»⭒•·~]|\s/\s)\s*")
TEMPO_CHANGED = re.compile(r"\b(?:slowed|sped[ -]?up|speed[ -]?up|nightcore|daycore|reverb|8d|\d+ ?hz|half[ -]?time|"
                           r"double[ -]?time|live|unplugged|remix|mashup|cover|covered|acoustic|piano version|instrumental|"
                           r"karaoke|bass boosted?|chopped|screwed|phonk|jumpstyle|extended|edit|tiktok version|"
                           r"\d+ (?:minutes?|hours?)|loop(?:ed)?|orchestral|lofi|lo-fi)\b", re.I)


def tempo_changed(title):
    """A version with a tempo or key of its own: sped up, slowed, live, a remix or a cover..."""
    return bool(TEMPO_CHANGED.search(title or ""))


def find_named(entries, title, artist):
    """entries (song key -> {"title", "artist", ...}): this song's own entry, whatever this version of
    it is called. Gives (key, entry), or (None, None)."""
    key = song_key(title, artist)
    if key in entries:
        return key, entries[key]
    text = plain(f"{title} {artist}")
    if not text:
        return None, None
    words, squashed = set(text.split()), text.replace(" ", "")
    parts = {plain(x) for x in TITLE_PARTS.split(title or "")} | {plain(title)}
    import classical
    best, best_len = None, 0
    for k, e in entries.items():
        if not isinstance(e, dict) or not e.get("title"):
            continue
        name, who = plain(song_core(e["title"], e.get("artist"))), plain(main_artist(e.get("artist"))).replace(" ", "")
        if not name:
            continue
        hit = False
        if who and who in squashed:
            # the part may also say who's singing: "Sidney Gish Imposter Syndrome", "... by Sidney Gish"
            for part in parts:
                rest = part.replace(" ", "").replace(who, "", 1) if who in part.replace(" ", "") else None
                if part == name or (rest is not None and re.sub(r"^by|by$", "", rest) == name.replace(" ", "")):
                    hit = True
                    break
        if not hit and classical.is_classical(e["title"], e.get("artist") or ""):
            need = set(plain(e["title"]).split()) - {"s", "the", "a", "in", "of"}
            hit = len(need) >= 2 and need <= words
        if hit and len(name) > best_len:
            best, best_len = k, len(name)
    return (best, entries[best]) if best else (None, None)


def shared_for(vid, title="", artist=""):
    """facts.json's entry for this song: the facts, trends and vibe of the song (found by name, so any
    upload of it), with the tempo and key only if they were given for this very upload (or for none)."""
    sh = shared_songs()
    out = {}
    named = find_named(sh["by_name"], title, artist)[1] if title else None
    if not named and is_cheese_song(title, artist):   # (every upload of it, whoever posted it)
        named = sh["by_name"].get(song_key("Grilled Cheese Obama Sandwich", "Typo Joe"))
    if named:
        # (tempo and key given for the song, not one upload: for every version that isn't changed)
        out.update({k: v for k, v in named.items() if k in NOTE_KEYS or named.get("id") == vid
                    or (not named.get("id") and not tempo_changed(title))})
    exact = sh["by_id"].get(vid)
    if exact:
        out.update(exact)
    return out


# Your own facts, trends, vibe and hidden Wikipedia lines belong to the song, not to one upload of it:
# kept by its name and artist (data/songnotes.json), so every version of it shows them. So do tempo and
# key, for every version that isn't changed: a sped-up, slowed or live version, a remix or a cover has
# its own (kept with that upload).
NOTES_FILE = DATA / "songnotes.json"
NOTE_KEYS = ("vibe", "facts", "trends", "hide", "private")
notes_lock = threading.Lock()
_notes = {}


def notes():
    with notes_lock:
        if "songs" not in _notes:
            try:
                got = json.loads(NOTES_FILE.read_text("utf-8"))
                _notes["songs"] = got if isinstance(got, dict) else {}
            except (OSError, ValueError):
                _notes["songs"] = {}
            # (before 3.19, names in other alphabets all got the key "|": every note gets its key again
            # from its own title and artist, so each one goes back to its own song)
            rekeyed = {}
            for k, n in _notes["songs"].items():
                nk = song_key(n.get("title"), n.get("artist")) if isinstance(n, dict) and n.get("title") else k
                if nk in rekeyed:
                    for f in NOTE_KEYS:
                        if n.get(f) and not rekeyed[nk].get(f):
                            rekeyed[nk][f] = n[f]
                else:
                    rekeyed[nk] = n
            if list(rekeyed) != list(_notes["songs"]):
                _notes["songs"] = rekeyed
                _notes_save()
            # from 3.04-3.06, these were kept with one upload: move them to the song
            moved = []
            with info_lock:
                for vid, i in INFO.items():
                    m, name = i.get("mine") or {}, i.get("name") or []
                    if len(name) >= 2 and name[0] and any(m.get(k) for k in NOTE_KEYS):
                        n = _notes["songs"].setdefault(song_key(*name[:2]), {"title": name[0], "artist": name[1]})
                        for k in NOTE_KEYS:
                            if m.get(k) and not n.get(k):
                                n[k] = m[k]
                        moved.append(vid)
            # (before 3.21 tempo and key stayed with one upload: an unchanged one's go to the song)
            for vid, i in list(INFO.items()):
                m, name = i.get("mine") or {}, i.get("name") or []
                if len(name) >= 2 and name[0] and (m.get("bpm") or m.get("key")) and not tempo_changed(name[0]):
                    k, n = find_named(_notes["songs"], *name[:2])
                    n = _notes["songs"].setdefault(k or song_key(*name[:2]), n or {"title": name[0], "artist": name[1]})
                    if not (n.get("bpm") or n.get("key")):
                        n.update({f: m[f] for f in ("bpm", "key") if m.get(f)})
                        moved.append(None)
            for vid in moved:
                if vid:
                    info_set(vid, mine={k: v for k, v in INFO[vid]["mine"].items() if k not in NOTE_KEYS})
            if moved:
                _notes_save()
        return _notes["songs"]


def _notes_save():
    tmp = NOTES_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(_notes["songs"], ensure_ascii=False, separators=(",", ":")), "utf-8")
    os.replace(tmp, NOTES_FILE)


def note_for(title, artist):
    """Your notes for this song, from any version of it. Its tempo and key only for an unchanged version."""
    if not title:
        return {}
    songs = notes()
    with notes_lock:
        n = dict(find_named(songs, title, artist)[1] or {})
    if tempo_changed(title):
        n.pop("bpm", None)
        n.pop("key", None)
    return n


def note_set(title, artist, note):
    songs = notes()
    with notes_lock:
        key, had = find_named(songs, title, artist)
        had = had or {}
        if not key:
            key = song_key(title, artist)
        keep = {k: note[k] for k in NOTE_KEYS if note.get(k)}
        # tempo and key: from an unchanged version they're the song's; a changed one keeps the song's as they were
        for k in ("bpm", "key"):
            v = had.get(k) if tempo_changed(title) else note.get(k)
            if v:
                keep[k] = v
        if keep:
            # (the entry keeps the song's own name when it was found through another version of it)
            songs[key] = {"title": had.get("title") or title, "artist": had.get("artist") or artist, **keep}
        else:
            songs.pop(key, None)
        _notes_save()


def info_view(have, shared=None):
    """A song's info with facts.json's (shared) and your own changes (have["mine"]) on top of what
    the PC worked out. Yours win."""
    have, mine, shared = dict(have), have.get("mine") or {}, shared or {}
    for k in ("bpm", "key"):
        v = mine.get(k) or shared.get(k)
        if v:
            have[k] = v
    if mine.get("bpm") or mine.get("key") or shared.get("bpm") or shared.get("key"):
        if have.get("bpm"):
            have["feel"] = feel_word(have["bpm"], (have.get("key") or "").split(" ")[-1])
    return have


def song_feel(x, sr):
    """Tempo (BPM) and key of a song, from its samples (mono, sample rate sr)."""
    import numpy as np
    if len(x) < sr * 8:
        return {}
    # tempo: how often the sound "starts" again (spectral flux), and which beat length repeats best
    n, hop = 1024, 128
    fps = sr / hop
    count = (len(x) - n) // hop
    win = np.hanning(n).astype("float32")
    flux = np.zeros(count, "float32")
    prev = None
    for a in range(0, count, 4096):
        starts = np.arange(a, min(count, a + 4096)) * hop
        mag = np.log1p(100 * np.abs(np.fft.rfft(x[starts[:, None] + np.arange(n)] * win, axis=1)))
        before = np.vstack([prev if prev is not None else mag[:1], mag[:-1]])
        flux[a:a + len(starts)] = np.maximum(0, mag - before).sum(1)
        prev = mag[-1:]
    w = int(fps)
    o = flux - np.convolve(flux, np.ones(w) / w, mode="same")
    o = np.maximum(o, 0)
    o -= o.mean()
    f = np.fft.rfft(o, 2 * len(o))
    ac = np.fft.irfft(np.abs(f) ** 2)[:len(o)]
    ac /= ac[0] or 1
    lags = np.arange(int(fps * 60 / 200), int(fps * 60 / 55) + 1)
    bpm_of = fps * 60 / lags
    prior = np.exp(-0.5 * (np.log2(bpm_of / 120) / 0.9) ** 2)
    # a beat also repeats at 2 and 4 beats: count those too, so the beat itself wins over its halves
    harm = ac[lags] + 0.5 * ac[np.minimum(2 * lags, len(ac) - 1)] + 0.25 * ac[np.minimum(4 * lags, len(ac) - 1)]
    score = harm * prior
    i = int(np.argmax(score))
    lag = float(lags[i])
    if 0 < i < len(lags) - 1:                      # between two lags: the peak's true place
        y0, y1, y2 = score[i - 1], score[i], score[i + 1]
        d = y0 - 2 * y1 + y2
        if d:
            lag += 0.5 * (y0 - y2) / d
    bpm = 60 * fps / lag
    # key: how much of each of the 12 notes sounds through the song, against the major and minor keys
    n2, hop2 = 8192, 4096
    count2 = (len(x) - n2) // hop2
    freqs = np.fft.rfftfreq(n2, 1 / sr)
    band = (freqs > 65) & (freqs < 2000)
    pc = (np.round(12 * np.log2(freqs[band] / 440) + 69).astype(int)) % 12
    chroma = np.zeros(12)
    win2 = np.hanning(n2).astype("float32")
    for a in range(0, count2, 256):
        starts = np.arange(a, min(count2, a + 256)) * hop2
        mag = np.abs(np.fft.rfft(x[starts[:, None] + np.arange(n2)] * win2, axis=1))[:, band]
        c = np.zeros((len(starts), 12))
        for k in range(12):
            c[:, k] = mag[:, pc == k].sum(1)
        c /= c.max(1, keepdims=True) + 1e-9           # each moment counts the same, loud or soft
        chroma += c.sum(0)
    best = None
    for k in range(12):
        for mode, prof in (("major", MAJOR), ("minor", MINOR)):
            r = float(np.corrcoef(chroma, np.roll(prof, k))[0, 1])
            if not best or r > best[0]:
                best = (r, k, mode)
    _, k, mode = best
    return {"bpm": int(round(bpm)), "key": f"{KEYS[k]} {mode}", "mode": mode}


def feel_word(bpm, mode):
    if mode == "minor":
        return "Moody" if bpm < 90 else "Bittersweet" if bpm < 120 else "Intense"
    return "Mellow" if bpm < 90 else "Feel-good" if bpm < 120 else "Upbeat"


def vibe_word(bpm, mode):
    """The kind of moment a song fits, as people put it online. A guess from tempo and key, not a fact."""
    if mode == "minor":
        return ("3 a.m. in your feelings" if bpm < 80 else "Night drive" if bpm < 105
                else "Main character, rainy window" if bpm < 125 else "Villain era")
    return ("Low cortisol, slow Sunday" if bpm < 85 else "Low cortisol, everything's easy" if bpm < 110
            else "Main character walk" if bpm < 128 else "Gym, no days off" if bpm < 150 else "Zoomies")


def make_feel(vid, path):
    try:
        d = song_feel(song_samples(path, 11025), 11025)
        info_set(vid, bpm=d.get("bpm") or 0, key=d.get("key") or "",
                 feel=feel_word(d["bpm"], d["mode"]) if d.get("bpm") else "")
    except Exception as e:
        log(f"couldn't measure the tempo of {vid}: {e}")
        info_set(vid, bpm=0, key="", feel="")
    finally:
        feel_jobs.discard(vid)


FACT_WORDS = re.compile(
    r"number[- ]one|No\. ?1\b|peaked|charts?\b|record|Grammy|Brit Award|award|certified|platinum|diamond|billion|"
    r"million|first|best[- ]selling|inspired|wrote|written|sampl|viral|TikTok|covered|Guinness|banned|longest|"
    r"fastest|most[- ]streamed|Hot 100|Billboard|ranked|Rolling Stone|dedicated|recorded|years? old|youngest|"
    r"originally|nickname|meme|soundtrack|film|Super Bowl|Eurovision", re.I)
# Where a song went viral: TikTok sounds, memes, edits, "aesthetic" videos... Wikipedia's articles
# usually say so further down (Legacy, In popular culture), not in the intro.
TREND_WORDS = re.compile(
    r"TikTok|viral|meme|trend|challenge|Reels|Instagram|YouTube Shorts|Vine\b|lip[- ]?sync|sped[- ]up|slowed|"
    r"resurg|renewed popularity|internet|social media|edits?\b|aesthetic|dance craze|user-generated|"
    r"soundtrack(?:ed)? (?:to|for) (?:videos|clips)|used in (?:\w+ ){0,3}videos", re.I)
ABBREV_END = re.compile(r"(?:\b(?:[A-Z]\.){1,3}|\b(?:Mr|Mrs|Ms|Dr|St|Jr|Sr|Vol|No|feat|ft|vs|Op|approx|Nos)\.)$")


def wiki_api(params):
    r = requests.get("https://en.wikipedia.org/w/api.php", timeout=10,
                     params={**params, "format": "json", "formatversion": 2},
                     headers={"User-Agent": "Waltz music player (self-hosted)"})
    r.raise_for_status()
    return r.json()


def plain(s):
    return re.sub(r"\s+", " ", fold((s or "").replace("&", "and"))).strip()


def song_core(title, artist):
    t = re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", title or "")
    t = re.sub(r"\s+(?:feat|ft)\.?\s.*$", "", t, flags=re.I)
    if " - " in t:                                    # "Artist - Song"
        a, b = t.split(" - ", 1)
        t = b if plain(main_artist(artist)) and plain(main_artist(artist)) in plain(a) else a
    return t.strip(" -–\"'")


def sentences(text):
    out = []
    for s in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"“‘'])", re.sub(r"\s+", " ", text or "").strip()):
        if out and ABBREV_END.search(out[-1]):
            out[-1] += " " + s
        else:
            out.append(s)
    return [s for s in out if 25 <= len(s) <= 320]


def wiki_facts(title, artist):
    """A Wikipedia page about the song (or else its artist): what it is, and a few fun facts."""
    core, who = song_core(title, artist), main_artist(artist)
    page, kind = None, "song"
    if core:
        found = wiki_api({"action": "query", "list": "search", "srsearch": f"{core} {who} song".strip(),
                          "srlimit": 8, "srprop": "snippet"})["query"]["search"]
        for r in found:
            name = r["title"]
            m = re.match(r"^(.*?)\s*\(([^)]*)\)$", name)
            bare, why = (m.group(1), m.group(2).lower()) if m else (name, "")
            snip = plain(re.sub(r"<[^>]+>", "", r.get("snippet", "")))
            if not plain(core) or plain(bare) != plain(core) or "album" in why or "film" in why or "novel" in why:
                continue
            if (why and ("song" in why or "single" in why or (plain(who) and plain(who) in plain(why))))\
                    or (plain(who) and plain(who) in snip) or re.search(r"\b(song|single|composition|piece)\b", snip):
                page = name
                break
    if not page and who:
        kind = "artist"
        found = wiki_api({"action": "query", "list": "search", "srsearch": who, "srlimit": 5,
                          "srprop": "snippet"})["query"]["search"]
        for r in found:
            bare = re.sub(r"\s*\([^)]*\)$", "", r["title"])
            snip = plain(re.sub(r"<[^>]+>", "", r.get("snippet", "")))
            if plain(who) and plain(bare) == plain(who) and re.search(r"\b(singer|rapper|band|musician|composer|songwriter|"
                                                        r"producer|group|duo|dj|artist|record)", snip):
                page = r["title"]
                break
    if not page:
        return None
    got = wiki_api({"action": "query", "prop": "extracts", "explaintext": 1, "redirects": 1,
                    "titles": page})["query"]["pages"][0]
    text = got.get("extract") or ""
    intro, _, body = text.partition("\n==")
    lines = sentences(intro)
    if not lines:
        return None
    rest = lines[1:]
    good = [s for s in rest if FACT_WORDS.search(s)]
    good = sorted(good, key=lambda s: -len(FACT_WORDS.findall(s)))[:3]
    facts = [s for s in rest if s in good] or rest[:2]
    trends = []
    if kind == "song":                             # the whole article, minus its lists of references
        body = re.split(r"\n==+ ?(?:References|Notes|External links|See also|Track ?listings?|Personnel|"
                        r"Credits(?: and personnel)?|Charts|Certifications|Release history) ?==+", "\n==" + body)[0]
        body = "\n".join(l for l in body.split("\n") if not l.lstrip().startswith("=="))
        seen = set(facts)
        for x in sentences(intro) + sentences(body):
            if x not in seen and len(TREND_WORDS.findall(x)) and not re.search(r"\bchart|Billboard|peaked", x):
                seen.add(x)
                trends.append(x)
        trends = sorted(trends, key=lambda x: -len(TREND_WORDS.findall(x)))[:2]
    name = got.get("title") or page
    return {"kind": kind, "page": name, "about": lines[0], "facts": facts[:3], "trends": trends,
            "url": "https://en.wikipedia.org/wiki/" + requests.utils.quote(name.replace(" ", "_"))}


def make_wiki(vid, title, artist):
    try:
        info_set(vid, wiki=wiki_facts(title, artist), wiki_at=int(time.time()))
    except Exception as e:
        wiki_tried[vid] = time.time()
        log(f"couldn't look up {title!r} on Wikipedia: {e}")
    finally:
        wiki_jobs.discard(vid)


@app.get("/api/about/<vid>")
def about_song(vid):
    """BPM, key, feel and fun facts ({"wait": true} while some of it is still being worked out).
    auto=1: just what's known or can be worked out without fetching the song."""
    if not ID_RE.match(vid):
        abort(404)
    title, artist = request.args.get("t", ""), request.args.get("a", "")
    with info_lock:
        have = dict(INFO.get(vid) or {})
    wait = False
    if "bpm" not in have:
        src = cached(vid, "webm") or cached(vid, "m4a")
        if src:
            if vid not in feel_jobs:
                feel_jobs.add(vid)
                pulse_pool.submit(make_feel, vid, src)
            wait = True
        elif request.args.get("auto") != "1":     # the PC needs the song first
            f = request.args.get("f", "opus")
            keep_copy(vid, f if f in FORMATS else "opus")
            wait = True
    stale = ("wiki" in have and have["wiki"] is None and time.time() - (have.get("wiki_at") or 0) > 30 * 86400)\
        or (have.get("wiki") and have["wiki"].get("kind") == "song" and "trends" not in have["wiki"])
    shared = shared_for(vid, title, artist)
    note = note_for(title, artist)
    mine = {**{k: v for k, v in (have.get("mine") or {}).items() if k not in NOTE_KEYS},
            **{k: v for k, v in note.items() if k in NOTE_KEYS}}
    for k in ("bpm", "key"):                 # (the song's, for an unchanged version: note_for leaves changed ones out)
        if note.get(k):
            mine[k] = note[k]
    have["mine"] = mine
    view = info_view(have, shared)
    if view.get("bpm"):
        view["vibe"] = vibe_word(view["bpm"], (view.get("key") or "").split(" ")[-1])
    if mine.get("vibe") or shared.get("vibe"):
        view["vibe"] = mine.get("vibe") or shared["vibe"]
    if any(shared.get(k) for k in ("vibe", "facts", "trends", "hide")):
        view["shared"] = {k: shared[k] for k in ("vibe", "facts", "trends", "hide") if shared.get(k)}
    if title and ("wiki" not in have or stale) and time.time() - wiki_tried.get(vid, 0) > 600:
        if vid not in wiki_jobs:
            wiki_jobs.add(vid)
            threading.Thread(target=make_wiki, args=(vid, title, artist), daemon=True).start()
        wait = True
    view.pop("wiki_at", None)
    if not view.get("mine"):
        view.pop("mine", None)
    return jsonify(**view, wait=wait)


@app.put("/api/about/<vid>")
def edit_song_info(vid):
    """Your own changes to a song's info: its tempo and key (when the PC's guess is off), its vibe, your
    own facts and trends, and Wikipedia facts to hide. Kept apart from what the PC works out, so a new
    measurement or Wikipedia lookup never undoes them."""
    if not ID_RE.match(vid):
        abort(404)
    d = request.get_json(silent=True) or {}
    keys = {f"{k} {m}" for k in KEYS for m in ("major", "minor")}
    text = lambda v, n: re.sub(r"\s+", " ", str(v or "")).strip()[:n]
    lines = lambda v, n: [x for x in (text(x, 400) for x in (v if isinstance(v, list) else [])[:n]) if x]
    mine = {}
    try:
        bpm = int(round(float(d.get("bpm") or 0)))
    except (TypeError, ValueError):
        bpm = 0
    if 30 <= bpm <= 300:
        mine["bpm"] = bpm
    if text(d.get("key"), 20) in keys:
        mine["key"] = text(d.get("key"), 20)
    for k, n in (("vibe", 60),):
        if text(d.get(k), n):
            mine[k] = text(d.get(k), n)
    if d.get("private"):
        mine["private"] = True
    for k, n in (("facts", 10), ("trends", 10), ("hide", 20)):
        if lines(d.get(k), n):
            mine[k] = lines(d.get(k), n)
    title, artist = text(d.get("title"), 200), text(d.get("artist"), 200)
    if title:                                   # the song's own: for every upload of it
        note_set(title, artist, mine)
        # (tempo and key too, unless this version is changed: sped up, live, a remix... keeps its own here)
        mine = {k: v for k, v in mine.items() if k not in NOTE_KEYS and (tempo_changed(title) or k not in ("bpm", "key"))}
    info_set(vid, mine=mine, name=[title, artist])
    return jsonify(ok=True)


FACT_ORDER = ("id", "title", "artist", "bpm", "key", "vibe", "facts", "trends", "hide")


def fact_id(x):
    return ("id", x["id"]) if x.get("id") else ("name", song_key(x.get("title"), x.get("artist")))


def build_facts(base):
    """facts.json's songs (base) with your own changes on top: the song's facts, trends and vibe (by
    name, for any upload of it), and tempo and key for the upload you changed. Songs you marked
    "don't share" are left out."""
    by = {fact_id(x): dict(x) for x in base if isinstance(x, dict)}
    for key, n in notes().items():
        if n.get("private"):
            continue
        by[("name", key)] = {**(by.get(("name", key)) or {}), **{k: v for k, v in n.items() if k != "private"}}
    with info_lock:
        items = [(v, dict(i)) for v, i in INFO.items() if (i.get("mine") or {}).get("bpm") or (i.get("mine") or {}).get("key")]
    for vid, i in items:
        t, a = (i.get("name") or ["", ""])[:2]
        if (note_for(t, a) or {}).get("private"):
            continue
        x = by.get(("id", vid)) or {}
        x.update(id=vid, title=t or x.get("title", ""), artist=a or x.get("artist", ""))
        for k in ("bpm", "key"):
            if i["mine"].get(k):
                x[k] = i["mine"][k]
        by[("id", vid)] = x
    songs = sorted(({k: x[k] for k in FACT_ORDER if x.get(k)} for x in by.values()),
                   key=lambda x: (plain(x.get("artist")), plain(x.get("title"))))
    return songs, "{\n  \"songs\": [\n" + ",\n".join("    " + json.dumps(x, ensure_ascii=False) for x in songs) + "\n  ]\n}\n"


def facts_waiting(songs=None):
    """How many songs have changes that aren't in facts.json yet."""
    if songs is None:
        songs = build_facts(shared_songs()["songs"])[0]
    have = {fact_id(x): {k: x[k] for k in FACT_ORDER if x.get(k)} for x in shared_songs()["songs"]}
    return sum(1 for x in songs if have.get(fact_id(x)) != x)


# Sharing by itself: with a GitHub key that may change this repository (only its owner has one),
# Waltz puts your new fun facts in facts.json on GitHub, in one go: once 10 songs have changes
# waiting, or a week after the first one. Everyone's Waltz picks them up with its next update.
PUBLISH_TOKEN = DATA / "github_publish_token.txt"
SHARE_STATE = DATA / "share.json"
SHARE_BATCH, SHARE_WAIT = 10, 7 * 86400
share_lock = threading.Lock()


def share_state():
    try:
        return json.loads(SHARE_STATE.read_text("utf-8"))
    except (OSError, ValueError):
        return {"auto": True}


def share_state_set(**kw):
    st = {**share_state(), **kw}
    SHARE_STATE.write_text(json.dumps(st), "utf-8")
    return st


def publish_key():
    try:
        return PUBLISH_TOKEN.read_text("utf-8").strip()
    except OSError:
        return ""


def gh(method, path, **kw):
    return requests.request(method, f"{UPDATE_API}/repos/{update_repo()}{path}", timeout=30,
                            headers={"Authorization": "Bearer " + publish_key(), "User-Agent": "waltz",
                                     "Accept": "application/vnd.github+json"}, **kw)


def publish_facts(why="by hand"):
    """Put facts.json, with all your waiting changes, on GitHub as one commit. Gives (n, message)."""
    import base64
    with share_lock:
        if not publish_key() or not update_repo():
            return 0, "Sharing isn't set up on this PC."
        r = gh("GET", "/contents/facts.json", params={"ref": "main"})
        if r.status_code not in (200, 404):
            raise RuntimeError(f"GitHub said {r.status_code}")
        sha, base = None, []
        if r.status_code == 200:
            sha = r.json()["sha"]
            try:
                base = json.loads(base64.b64decode(r.json()["content"]).decode("utf-8")).get("songs") or []
            except ValueError:
                base = []
        songs, text = build_facts(base)
        old = {fact_id(x): x for x in base if isinstance(x, dict)}
        n = sum(1 for x in songs if old.get(fact_id(x)) != x)
        if not n:
            share_state_set(first_waiting=None)
            return 0, "Nothing new to share."
        body = {"message": f"Fun facts: {n} song{'s' if n != 1 else ''}", "branch": "main",
                "content": base64.b64encode(text.encode("utf-8")).decode("ascii")}
        if sha:
            body["sha"] = sha
        w = gh("PUT", "/contents/facts.json", json=body)
        if w.status_code not in (200, 201):
            raise RuntimeError(f"GitHub said {w.status_code}: {w.json().get('message', '') if w.content else ''}")
        tmp = SHARED_FILE.with_suffix(".tmp")       # the same file the update will bring
        tmp.write_text(text, "utf-8")
        os.replace(tmp, SHARED_FILE)
        share_state_set(first_waiting=None, last=int(time.time()), last_n=n)
        log(f"shared fun facts for {n} song{'s' if n != 1 else ''} on GitHub ({why})")
        return n, f"Shared {n} song{'s' if n != 1 else ''}. Everyone gets them with their next update."


def share_tick():
    st = share_state()
    if not publish_key() or not st.get("auto", True):
        return
    n = facts_waiting()
    if not n:
        if st.get("first_waiting"):
            share_state_set(first_waiting=None)
        return
    first = st.get("first_waiting") or share_state_set(first_waiting=int(time.time()))["first_waiting"]
    if n >= SHARE_BATCH or time.time() - first >= SHARE_WAIT:
        publish_facts(f"{n} songs waiting" if n >= SHARE_BATCH else "a week's worth")


def share_keeper():
    """Shares waiting fun facts by itself, in batches (checked every hour)."""
    time.sleep(90)
    while True:
        try:
            share_tick()
        except Exception as e:
            log(f"sharing fun facts didn't work: {e}")
        time.sleep(3600)


@app.get("/api/facts/export")
def export_facts():
    """facts.json as it would be with your own changes added, how many songs are waiting, and how
    sharing is set up."""
    songs, body = build_facts(shared_songs()["songs"])
    st = share_state()
    return jsonify(text=body, songs=len(songs), yours=len(notes()), waiting=facts_waiting(songs),
                   repo=update_repo(), can_share=bool(publish_key()), auto=st.get("auto", True),
                   batch=SHARE_BATCH, first_waiting=st.get("first_waiting"), last=st.get("last"), last_n=st.get("last_n"))


@app.post("/api/facts/share")
def share_now():
    try:
        n, msg = publish_facts()
    except Exception as e:
        return jsonify(ok=False, msg=f"Couldn't share: {e}"), 502
    return jsonify(ok=True, n=n, msg=msg)


@app.post("/api/facts/settings")
def share_settings():
    d = request.get_json(silent=True) or {}
    if "auto" in d:
        share_state_set(auto=bool(d["auto"]))
    if "key" in d:
        key = str(d.get("key") or "").strip()
        if not key:
            PUBLISH_TOKEN.unlink(missing_ok=True)
            return jsonify(ok=True)
        if not re.fullmatch(r"[A-Za-z0-9_]{20,255}", key) or not update_repo():
            return jsonify(ok=False, msg="That doesn't look like a GitHub key."), 400
        r = requests.get(f"{UPDATE_API}/repos/{update_repo()}", timeout=20,
                         headers={"Authorization": "Bearer " + key, "User-Agent": "waltz", "Accept": "application/vnd.github+json"})
        if r.status_code != 200:
            return jsonify(ok=False, msg="GitHub didn't accept that key."), 400
        if not (r.json().get("permissions") or {}).get("push"):
            return jsonify(ok=False, msg="That key can't change this repository. Give it Contents: Read and write."), 400
        PUBLISH_TOKEN.write_text(key, "utf-8")
    return jsonify(ok=True)


# ======================= sheet music (classical) =======================
# Classical pieces get their printed sheet music, the whole score to scroll through.
# The app says what the song is (title, artist, album); the PC finds the piece in the free Mutopia
# library (classical/) and downloads its PDF once (and the MIDI files, to tell which movement it is);
# pages are drawn from it for the phone (sheetpdf.py). Or you give it your own sheet music (a PDF,
# or a MuseScore file).
SHEETS = DATA / "sheets"
MUTOPIA = DATA / "mutopia"   # the score files downloaded from it, kept
sheet_pool = ThreadPoolExecutor(max_workers=1)
sheet_jobs: dict = {}        # vid -> when the job started
song_meta: dict = {}         # vid -> (title, artist, album, duration)
SHEET_V = 3                  # 3: just the pages (older ones had bar places and times)
SHEET_TYPES = (".pdf", ".mscz", ".mscx", ".mxl", ".musicxml", ".xml")


def mutopia_score(title, artist, album, duration):
    """The best fitting piece on Mutopia: (its PDF, info), or None. (A piece in movements: the
    movement closest in length to the song, from the length of each one's MIDI file.)"""
    import classical
    import midi
    best = None
    for pts, piece in classical.find(title, artist, album, most=3):
        try:
            files = classical.midis(piece, MUTOPIA)
        except Exception as e:
            log(f"couldn't get the score {piece['p']} from Mutopia: {e}")
            continue
        for name, data in files[:8]:
            try:
                sc = midi.read(data)
            except Exception:
                continue
            end = max(n[0] + n[1] for n in sc["notes"])
            rank = pts - 4 * abs(math.log(max(end, 1) / max(float(duration or end), 1)))
            if not best or rank > best[0]:
                best = (rank, piece, name)
    if not best:
        return None
    _, piece, name = best
    classical.pdf(piece, name, MUTOPIA)
    pdf = MUTOPIA / piece["p"] / f"{name}.pdf"             # (kept there; pages are drawn from it)
    return pdf, {"by": "Mutopia", "title": piece["t"], "composer": piece["n"],
                 "link": classical.index()["source"] + piece["p"] + "/"}


SCORE_VIDEO = "bv*[vcodec^=avc1][height<=720][ext=mp4]/bv*[height<=720][ext=mp4]/bv*[vcodec^=avc1][ext=mp4]"


def is_score_video(vid):
    return (song_meta.get(vid) or ("", "", ""))[2].startswith("Score video") and not (SHEETS / f"{vid}.pdf").exists()


def get_score_video(vid):
    """A score video: just its picture (the sound is the song itself), kept as
    data/sheets/<vid>/score.mp4, sharp enough to read (720p) and small."""
    import shutil as sh
    folder = SHEETS / vid
    album = song_meta.get(vid, ("", "", "", 0))[2]
    try:
        sh.rmtree(folder, ignore_errors=True)
        folder.mkdir(parents=True)
        opts = {"quiet": True, "no_warnings": True, "noprogress": True, "noplaylist": True, "format": SCORE_VIDEO,
                "outtmpl": str(folder / "dl.%(ext)s")}
        with yt_dlp.YoutubeDL(with_cookies(opts)) as y:
            y.extract_info(f"https://www.youtube.com/watch?v={vid}", download=True)
        got = folder / "dl.mp4"
        if not got.exists() or got.stat().st_size < 10000:
            raise RuntimeError("no video")
        os.replace(got, folder / "score.mp4")
        out = {"video": True, "by": album.split("·", 1)[1].strip() if "·" in album else ""}
        (SHEETS / f"{vid}.json").write_text(json.dumps(out))
        log(f"score video for {vid}: {(folder / 'score.mp4').stat().st_size / 1e6:.1f} MB")
    except Exception as e:
        log(f"score video for {vid} failed: {e}")
        (SHEETS / f"{vid}.json").write_text(json.dumps({"error": "Couldn't get the score video for this one"}))


def build_sheet(vid):
    """Makes data/sheets/<vid>.json: where the score's PDF is, and its pages' sizes."""
    import sheetpdf
    title, artist, album, duration = song_meta.get(vid, ("", "", "", 0))
    try:
        mine = SHEETS / f"{vid}.pdf"
        if is_score_video(vid):
            get_score_video(vid)
            return
        if mine.exists():
            pdf, info = mine, {"by": None}
        else:
            found = mutopia_score(title, artist, album, duration)
            if not found:
                (SHEETS / f"{vid}.json").write_text(json.dumps({"none": True}))
                return
            pdf, info = found
        pages = sheetpdf.sizes(pdf)
        out = {"pages": pages, **info, "file": str(pdf), "v": SHEET_V}
        tmp = SHEETS / f"{vid}.tmp"
        tmp.write_text(json.dumps(out, separators=(",", ":")))
        os.replace(tmp, SHEETS / f"{vid}.json")
        log(f"sheet music for {title or vid}: {len(pages)} pages")
    except ImportError:
        (SHEETS / f"{vid}.json").write_text(json.dumps({"error": "The PC is still installing what it needs for sheet music. Try again in a minute."}))
    except Exception as e:
        log(f"sheet music for {vid} failed: {e}")
        (SHEETS / f"{vid}.json").write_text(json.dumps({"error": "Couldn't get the sheet music for this one"}))
    finally:
        sheet_jobs.pop(vid, None)


def start_sheet(vid):
    if vid in sheet_jobs and time.time() - sheet_jobs[vid] < 300:
        return
    sheet_jobs[vid] = time.time()
    SHEETS.mkdir(exist_ok=True)
    sheet_pool.submit(build_sheet, vid)


@app.get("/api/sheet/<vid>")
def song_sheet(vid):
    if not ID_RE.match(vid):
        abort(404)
    import classical
    if request.args.get("t"):
        try:
            dur = float(request.args.get("d") or 0)
        except ValueError:
            dur = 0
        song_meta[vid] = (request.args.get("t", "")[:300], request.args.get("a", "")[:300],
                          request.args.get("al", "")[:300], dur)
    done, mine = SHEETS / f"{vid}.json", SHEETS / f"{vid}.pdf"
    if not mine.exists() and vid in song_meta and not is_score_video(vid) and not classical.is_classical(*song_meta[vid][:3]):
        return jsonify(classical=False)
    if done.exists() and vid not in sheet_jobs:
        d = json.loads(done.read_text())
        d.pop("file", None)
        # pieces it couldn't find, or couldn't get: look again after a day (an hour for errors)
        if d.get("pages") and d.get("v", 1) < SHEET_V:
            pass                                    # made by an older version: make it again
        elif not (d.get("none") or d.get("error")) or time.time() - done.stat().st_mtime < (3600 if d.get("error") else 86400):
            r = jsonify(d)
            r.headers["Cache-Control"] = "no-cache"
            return r
    if vid not in song_meta and not mine.exists():
        return jsonify(error="Update the app to see sheet music"), 400
    start_sheet(vid)
    return jsonify(wait=True), 202


@app.get("/api/sheet/<vid>/p<int:n>.png")
def sheet_page(vid, n):
    """A page of the sheet music, drawn from its PDF at the size the phone asks for."""
    if not ID_RE.match(vid):
        abort(404)
    try:
        import sheetpdf
        pdf = Path(json.loads((SHEETS / f"{vid}.json").read_text())["file"])
        width = max(400, min(2400, int(request.args.get("w") or 1240)))
        r = make_response(sheetpdf.page_png(pdf, n - 1, width))
    except (OSError, KeyError, ValueError, IndexError):
        abort(404)
    r.headers["Content-Type"] = "image/png"
    r.headers["Cache-Control"] = "private, max-age=86400"
    return r


@app.get("/api/sheet/<vid>/video.mp4")
def sheet_video(vid):
    """A score video's picture (the phone plays it in step with the song)."""
    p = SHEETS / vid / "score.mp4"
    if not ID_RE.match(vid) or not p.exists():
        abort(404)
    return send_file(p, mimetype="video/mp4", conditional=True)


def find_musescore():
    """MuseScore on this PC, if it's installed (it turns its own files and MusicXML into a PDF)."""
    import shutil as sh
    for name in ("MuseScore4", "MuseScore3", "mscore", "musescore"):
        if sh.which(name):
            return sh.which(name)
    for base in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", "")):
        for v in ("MuseScore 4", "MuseScore 3"):
            exe = Path(base) / v / "bin" / (v.replace(" ", "") + ".exe")
            if base and exe.exists():
                return str(exe)
    return None


def musescore_convert(data, ext):
    """A MuseScore or MusicXML file -> PDF, with MuseScore on this PC."""
    exe = find_musescore()
    if not exe:
        raise ValueError("For this kind of file, install MuseScore on the PC (or download the PDF version)")
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        src, dst = Path(d) / ("score" + ext), Path(d) / "score.pdf"
        src.write_bytes(data)
        subprocess.run([exe, "-o", str(dst), str(src)], capture_output=True, timeout=180)
        if not dst.exists():
            raise ValueError("MuseScore couldn't convert that file")
        return dst.read_bytes()


@app.route("/api/score/<vid>", methods=["POST", "DELETE"])
def song_score(vid):
    """Your own sheet music for a song (a PDF, or a MuseScore file), in place of Mutopia's."""
    if not ID_RE.match(vid):
        abort(404)
    files = [SHEETS / f"{vid}.{k}" for k in ("json", "pdf", "mid")]
    if request.method == "DELETE":
        for f in files:
            f.unlink(missing_ok=True)
        return jsonify(ok=True)
    name = (request.args.get("name") or "score.pdf").lower()
    ext = os.path.splitext(name)[1]
    data = request.get_data(cache=False)
    if ext not in SHEET_TYPES:
        return jsonify(error="Pick the sheet music as a PDF (or a MuseScore file)"), 400
    if not data or len(data) > 30 * 1024 * 1024:
        return jsonify(error="That file is empty or too big"), 400
    try:
        pdf = data if ext == ".pdf" else musescore_convert(data, ext)
        if not pdf.startswith(b"%PDF"):
            raise ValueError("That isn't a PDF file")
    except Exception as e:
        return jsonify(error=str(e) if isinstance(e, ValueError) else "That file couldn't be read"), 400
    SHEETS.mkdir(exist_ok=True)
    for f in files:
        f.unlink(missing_ok=True)
    (SHEETS / f"{vid}.pdf").write_bytes(pdf)
    sheet_jobs.pop(vid, None)
    start_sheet(vid)
    return jsonify(ok=True), 202


def parse_range(total):
    m = re.match(r"bytes=(\d*)-(\d*)$", request.headers.get("Range", "").strip())
    if not m or (not m.group(1) and not m.group(2)):
        return 0, total - 1, False
    if not m.group(1):                                     # "last N bytes"
        return max(0, total - int(m.group(2))), total - 1, True
    return int(m.group(1)), min(int(m.group(2)) if m.group(2) else total - 1, total - 1), True


def serve_with_head(vid, fmt, head):
    data, total, _ = head
    start, end, partial = parse_range(total)
    if start >= total:
        return Response(status=416, headers={"Content-Range": f"bytes */{total}"})

    up = None
    if end >= len(data):                                    # the rest comes from YouTube
        _, url, headers = resolve(vid, fmt)
        up = yt_open(url, headers, max(start, len(data)), end)
        # The rest must come from the very same file as the saved start. If YouTube's link
        # expired, or now points at a different version of the song, the two halves don't
        # fit together and the phone would "play" silence. Start over from YouTube instead.
        if up is None or yt_total(up) != total:
            if up is None:
                RESOLVED.pop((vid, fmt), None)
            else:
                up.close()
            HEADS.pop((vid, fmt), None)
            log(f"{vid}: saved start didn't match YouTube's file, starting it fresh")
            return None

    def body():
        try:
            if start < len(data):
                yield data[start:min(end + 1, len(data))]
            if up is not None:
                yield from yt_pieces(url, headers, max(start, len(data)), end, up)
        finally:
            if up is not None:
                up.close()
    keep_copy(vid, fmt)
    out = {"Accept-Ranges": "bytes", "Cache-Control": "no-store", "Content-Length": str(end - start + 1)}
    if partial:
        out["Content-Range"] = f"bytes {start}-{end}/{total}"
    return Response(stream_with_context(body()), status=206 if partial else 200, headers=out, mimetype=FORMATS[fmt][2])


def stream_growing(vid, fmt, url, m, start, want):
    """YouTube refused Waltz's own fetch, so yt-dlp is downloading the song (keep_copy started
    it). Send the phone the file as it grows, instead of waiting for all of it: an Opus song
    starts as soon as its first second is on the PC. (Not AAC: an iPhone needs that re-packed.)"""
    info = URL_INFO.get(url) or {}
    total = info.get("filesize")
    if not total:
        return None
    ext = FORMATS[fmt][1]
    out = CACHE / f"{vid}.dl.{info.get('ext') or ext}"
    places = [Path(str(out) + ".part"), out, CACHE / f"{vid}.{ext}"]   # where the bytes are, in order
    end = min(want if want is not None else total - 1, total - 1)
    if start > end:
        return None
    hdr = {"Accept-Ranges": "bytes", "Cache-Control": "no-store", "Content-Length": str(end - start + 1)}
    if m:
        hdr["Content-Range"] = f"bytes {start}-{end}/{total}"
    log(f"{vid}: sending it to the phone while yt-dlp downloads it (bytes {start}-{end})")

    def body():
        pos, last_growth, t0, first, misses = start, time.time(), time.time(), True, set()
        try:
            while pos <= end:
                got = b""
                for p in places:
                    try:
                        with open(p, "rb") as f:
                            f.seek(pos)
                            got = f.read(min(256 * 1024, end + 1 - pos))
                        break
                    except OSError as e:
                        if p.exists() and p.name not in misses:      # there, but Windows wouldn't let Waltz read it
                            misses.add(p.name)
                            log(f"{vid}: couldn't read {p.name} while it downloads: {e}")
                        continue
                if got:
                    if first:
                        first = False
                        log(f"{vid}: first bytes of the growing file went to the phone after {time.time() - t0:.1f}s")
                    pos += len(got)
                    last_growth = time.time()
                    yield got
                elif time.time() - last_growth > 30:
                    log(f"{vid}: the download stopped growing at byte {pos}; giving up on this stream")
                    return
                else:
                    time.sleep(0.1)
            if end - start > 1:
                log(f"{vid}: sent bytes {start}-{end} while it downloaded, done after {time.time() - t0:.1f}s")
        except GeneratorExit:
            log(f"{vid}: the phone stopped this stream at byte {pos} after {time.time() - t0:.1f}s")
            raise
    return Response(stream_with_context(body()), status=206 if m else 200, headers=hdr, mimetype=FORMATS[fmt][2])


def stream_through(vid, fmt):
    """YouTube's file passed straight through to the phone (the part it asks for), piece by piece."""
    _, url, headers = resolve(vid, fmt)
    keep_copy(vid, fmt)
    m = re.match(r"bytes=(\d+)-(\d*)$", request.headers.get("Range", "").strip())
    if request.headers.get("Range") and not m:
        return None                                       # (an unusual request: the whole file instead)
    start = int(m.group(1)) if m else 0
    want = int(m.group(2)) if m and m.group(2) else None
    up = yt_open(url, headers, start, want)
    if up is None:
        if fmt == "opus" and url in DIRECT_REFUSED:
            resp = stream_growing(vid, fmt, url, m, start, want)
            if resp is not None:
                request.environ["waltz.how"] = "sent while yt-dlp downloads it"
                return resp
        RESOLVED.pop((vid, fmt), None)
        return None
    total = yt_total(up)
    end = min(want if want is not None else total - 1, total - 1)
    out = {"Accept-Ranges": "bytes", "Cache-Control": "no-store", "Content-Length": str(end - start + 1)}
    if m:
        out["Content-Range"] = f"bytes {start}-{end}/{total}"

    def body():
        try:
            yield from yt_pieces(url, headers, start, end, up)
        finally:
            up.close()
    return Response(stream_with_context(body()), status=206 if m else 200, headers=out, mimetype=FORMATS[fmt][2])


@app.post("/api/screen-off")
def screen_off():
    """Turn off the PC's monitors (asked for from the phone). Runs the 'Waltz Screen Off' task,
    which runs as the person logged in, since this background service can't reach the screen."""
    if sys.platform == "darwin":                       # a Mac can do it straight away
        r = subprocess.run(["pmset", "displaysleepnow"], capture_output=True, text=True)
        return (jsonify(ok=True), 200) if r.returncode == 0 else (jsonify(error="Couldn't turn the screen off"), 500)
    if sys.platform != "win32":
        return jsonify(error="Only works on Windows and Macs"), 501
    r = subprocess.run(["schtasks", "/run", "/tn", "Waltz Screen Off"], capture_output=True, text=True,
                       creationflags=0x08000000)
    if r.returncode != 0:
        return jsonify(error="Run start.bat once more to set this up"), 500
    return jsonify(ok=True)


# Your own UI sounds: put a file named after a sound in data/sounds (success.mp3, tap.wav, like.m4a...)
# and the app plays it instead of its own. They stay on your PC.
SOUNDS_DIR = DATA / "sounds"
SOUND_TYPES = {".mp3": "audio/mpeg", ".wav": "audio/wav", ".m4a": "audio/mp4", ".aac": "audio/aac", ".ogg": "audio/ogg"}


def own_sounds():
    SOUNDS_DIR.mkdir(exist_ok=True)
    return {p.stem.lower(): p for p in SOUNDS_DIR.iterdir()
            if p.is_file() and p.suffix.lower() in SOUND_TYPES and p.stat().st_size < 2_000_000}


@app.get("/api/sounds")
def sounds_list():
    return jsonify(sorted(own_sounds()))


SOUND_NAMES = {"tap", "select", "open", "close", "on", "off", "like", "success", "party", "error", "update",
               "tick", "screen", "power", "swish", "hello"}


@app.put("/api/sounds/<name>")
def sound_save(name):
    """Your own sound for one of the app's sounds, sent from the phone."""
    name = name.lower()
    if name not in SOUND_NAMES:
        abort(404)
    raw = request.get_data(cache=False)
    if not raw or len(raw) > 2_000_000:
        return jsonify(error="Pick a sound file under 2 MB"), 400
    from urllib.parse import unquote
    ext = Path(unquote(request.headers.get("X-Filename", ""))).suffix.lower()
    if ext not in SOUND_TYPES:
        ext = {v: k for k, v in SOUND_TYPES.items()}.get((request.content_type or "").split(";")[0], ".mp3")
    for old in SOUNDS_DIR.glob(name + ".*"):
        old.unlink(missing_ok=True)
    (SOUNDS_DIR / (name + ext)).write_bytes(raw)
    log(f"New sound for “{name}” from the phone")
    return jsonify(ok=True)


@app.delete("/api/sounds/<name>")
def sound_reset(name):
    own_sounds()
    for p in SOUNDS_DIR.glob(name.lower() + ".*"):
        if p.suffix.lower() in SOUND_TYPES:
            p.unlink(missing_ok=True)
    return jsonify(ok=True)


@app.get("/api/sounds/<name>")
def sound_file(name):
    p = own_sounds().get(name.lower())
    if not p:
        abort(404)
    return send_file(p, mimetype=SOUND_TYPES[p.suffix.lower()], max_age=0)

# Shutting the PC down from the phone: in a minute, so it can still be called off (from the phone,
# or on Windows with "shutdown /a"). Waltz can't turn the PC back on: that's the power button.
shutdown_timer = None


@app.post("/api/pc/shutdown")
def pc_shutdown():
    global shutdown_timer
    cancel = bool((request.get_json(silent=True) or {}).get("cancel"))
    if sys.platform == "win32":
        cmd = ["shutdown", "/a"] if cancel else \
            ["shutdown", "/s", "/t", "60", "/c", "Waltz: your phone asked to shut down this PC in 1 minute."]
        r = subprocess.run(cmd, capture_output=True, text=True, creationflags=0x08000000)
        if r.returncode != 0 and not cancel:
            return jsonify(error="Windows didn't let Waltz shut the PC down"), 500
    elif sys.platform == "darwin":
        if shutdown_timer:
            shutdown_timer.cancel()
            shutdown_timer = None
        if not cancel:
            shutdown_timer = threading.Timer(60, lambda: subprocess.run(
                ["osascript", "-e", 'tell application "System Events" to shut down']))
            shutdown_timer.daemon = True
            shutdown_timer.start()
    else:
        return jsonify(error="Only works on Windows and Macs"), 501
    log("Shutdown called off (from the phone)" if cancel else "Shutting the PC down in 1 minute (asked for from the phone)")
    return jsonify(ok=True)


@app.post("/api/pc/restart")
def pc_restart():
    """Restart Waltz from the phone, like Restart in Waltz Control (so it ends grilled cheese mode too).
    Only when it runs in the background (or in Docker): that's what starts it again."""
    if os.environ.get("TUNES_SERVICE") != "1":
        return jsonify(error="Waltz is running in a window on the PC, not in the background: restart it there"), 501
    log("Restarting (asked for from the phone)")
    RESTART_FILE.write_text(secrets.token_hex(8), "utf-8")
    threading.Timer(0.5, lambda: os._exit(0)).start()
    return jsonify(ok=True)


# The PC's own lights (RGB fans, RAM, keyboard, mouse...), off and back on from the phone. Waltz asks
# OpenRGB (free, openrgb.org), which knows most brands' lights, through its SDK server on this PC.
# Before turning them off it keeps how each one was (data/lights_before.json), so they come back the same.
LIGHTS_SAVED = DATA / "lights_before.json"
LIGHTS_LOCK = threading.Lock()
LIGHTS_HOW = "Open OpenRGB on the PC and turn on its SDK server (Waltz's README says how)"


def rgb_lights():
    from openrgb import OpenRGBClient
    return OpenRGBClient("127.0.0.1", int(os.environ.get("WALTZ_OPENRGB_PORT", 6742)), "Waltz")


def _rgb(cs):
    return [[c.red, c.green, c.blue] for c in cs or []]


def lights_off(c):
    from openrgb import utils
    if not LIGHTS_SAVED.exists():          # (already off: keep the colors from before, not the black)
        was = []
        for d in c.devices:
            m = d.modes[d.active_mode]
            was.append({"name": d.name, "type": int(d.type), "mode": d.active_mode, "speed": m.speed,
                        "brightness": m.brightness, "direction": None if m.direction is None else int(m.direction),
                        "mode_colors": None if m.colors is None else _rgb(m.colors), "colors": _rgb(d.colors)})
        tmp = LIGHTS_SAVED.with_suffix(".tmp")
        tmp.write_text(json.dumps(was), "utf-8")
        tmp.replace(LIGHTS_SAVED)
    done = 0
    for d in c.devices:
        try:
            modes = {m.name.lower(): m for m in d.modes}
            if "off" in modes:
                d.set_mode(modes["off"], force=True)
            else:
                for name in ("direct", "static", "custom"):
                    if name in modes:
                        d.set_mode(modes[name], force=True)
                        break
                d.set_color(utils.RGBColor(0, 0, 0))
            done += 1
        except Exception as e:
            log(f"lights: couldn't turn off {d.name}: {e}")
    return done


def lights_on(c):
    from openrgb import utils
    import dataclasses
    try:
        saved = json.loads(LIGHTS_SAVED.read_text("utf-8"))
    except Exception:
        return 0
    left, done = list(saved), 0
    for d in c.devices:
        was = next((x for x in left if x["name"] == d.name and x["type"] == int(d.type)), None)
        if was is None or not 0 <= was["mode"] < len(d.modes):
            continue
        left.remove(was)
        try:
            m, keep = d.modes[was["mode"]], {}
            if was.get("speed") is not None and m.speed is not None:
                keep["speed"] = was["speed"]
            if was.get("brightness") is not None and m.brightness is not None:
                keep["brightness"] = was["brightness"]
            if was.get("direction") is not None and m.direction is not None:
                keep["direction"] = type(m.direction)(was["direction"])
            if was.get("mode_colors") is not None and m.colors is not None:
                keep["colors"] = [utils.RGBColor(*x) for x in was["mode_colors"]]
            m = dataclasses.replace(m, **keep)
            d.set_mode(m, force=True)
            if m.color_mode == utils.ModeColors.PER_LED and len(was["colors"]) == len(d.colors):
                d.set_colors([utils.RGBColor(*x) for x in was["colors"]])
            done += 1
        except Exception as e:
            log(f"lights: couldn't turn {d.name} back on: {e}")
    LIGHTS_SAVED.unlink(missing_ok=True)
    return done


@app.get("/api/pc/lights")
def pc_lights_state():
    return jsonify(off=LIGHTS_SAVED.exists())


@app.post("/api/pc/lights")
def pc_lights():
    off = bool((request.get_json(silent=True) or {}).get("off"))
    with LIGHTS_LOCK:
        try:
            c = rgb_lights()
        except ImportError:
            return jsonify(error="Waltz is still setting this up: restart Waltz and try again"), 503
        except Exception:
            return jsonify(error=LIGHTS_HOW), 503
        try:
            if not c.devices:
                return jsonify(error="OpenRGB doesn't see any lights on this PC"), 404
            n = lights_off(c) if off else lights_on(c)
        except Exception as e:
            log(f"lights: {e}")
            return jsonify(error=LIGHTS_HOW), 503
        finally:
            try:
                c.disconnect()
            except Exception:
                pass
    log(f"PC lights {'off' if off else 'back on'} ({n} device{'' if n == 1 else 's'}, asked for from the phone)")
    return jsonify(ok=True, off=off, devices=n)


# ======================= app files =======================
_ver = {}


def app_version():
    """A fingerprint of the player page, so phones can tell when there's a newer one."""
    f = STATIC / "index.html"
    m = f.stat().st_mtime_ns
    if _ver.get("m") != m:
        raw = f.read_bytes()
        v = hashlib.sha1(raw).hexdigest()[:12]
        page = raw.replace(b"__WALTZ_VER__", v.encode())
        _ver.update(m=m, raw=raw, v=v, page=page, gz=gzip.compress(page, 9))
    return _ver


@app.get("/")
def index():
    v = app_version()
    etag = f'"{v["v"]}"'
    # The phone opens Waltz from its saved copy and asks for the page again in the background each
    # time: if nothing changed, "304: same as yours" (a few bytes) instead of the whole page again.
    if etag in request.headers.get("If-None-Match", ""):
        r = make_response("", 304)
    elif "gzip" in request.headers.get("Accept-Encoding", ""):        # ~70% smaller on the way
        r = make_response(v["gz"])
        r.headers["Content-Encoding"] = "gzip"
    else:
        r = make_response(v["page"])
    r.headers["Content-Type"] = "text/html; charset=utf-8"
    r.headers["Cache-Control"] = "no-cache"
    r.headers["ETag"] = etag
    r.headers["Vary"] = "Accept-Encoding"
    return r


GZIP_TYPES = {"application/json", "text/html", "text/css", "text/plain", "application/javascript",
              "image/svg+xml", "application/manifest+json"}


@app.after_request
def compress_text(r):
    """Text answers (your library, search results, lyrics…) sent gzipped: often 70-80% smaller,
    which matters on mobile data and over Tailscale. Songs, pictures and streams are left alone."""
    try:
        if (r.status_code != 200 or r.direct_passthrough or r.is_streamed or "Content-Encoding" in r.headers
                or r.mimetype not in GZIP_TYPES or "gzip" not in request.headers.get("Accept-Encoding", "")):
            return r
        data = r.get_data()
        if len(data) < 1400:
            return r
        r.set_data(gzip.compress(data, 5))
        r.headers["Content-Encoding"] = "gzip"
        r.headers.add("Vary", "Accept-Encoding")
    except Exception:
        pass
    return r


def version_info():
    """Waltz's version number and what's new in it, from the VERSION file."""
    try:
        lines = (BASE / "VERSION").read_text("utf-8").splitlines()
    except OSError:
        lines = []
    return (lines[0].strip() if lines else "?"), (lines[1].strip() if len(lines) > 1 else "")


RUNNING_VERSION = version_info()[0]     # the version this running Waltz started as (the file can be newer)


@app.get("/api/version")
def version():
    name, notes = version_info()
    sha = UPDATE_SHA.read_text("utf-8").strip()[:7] if UPDATE_SHA.exists() else ""
    when = time.strftime("%b %d, %I:%M %p", time.localtime(UPDATE_SHA.stat().st_mtime)) if UPDATE_SHA.exists() else ""
    return jsonify(v=app_version()["v"], name=name, notes=notes, build=sha, updated=when, running=RUNNING_VERSION)


# ======================= putting Waltz on a phone =======================
# A page on the PC with a QR code of Waltz's address: point the iPhone's camera at it and tap, instead
# of typing a long address. The installer opens it at the end (and Waltz Control, option P). It only
# ever shows this PC's own address, looked up from Tailscale here, never the password, so it shows
# nothing to anyone that they wouldn't need to have found Waltz in the first place.
_addr = {"at": 0.0, "url": ""}


def public_address():
    """Waltz's https address from Tailscale Funnel ("" if there's none), asked at most once a minute."""
    if time.time() - _addr["at"] < 60:
        return _addr["url"]
    import shutil
    import subprocess
    exe = shutil.which("tailscale") or next((p for p in (r"C:\Program Files\Tailscale\tailscale.exe",
                                                          "/Applications/Tailscale.app/Contents/MacOS/Tailscale")
                                             if os.path.exists(p)), None)
    url = ""
    if exe:
        try:
            out = subprocess.run([exe, "funnel", "status"], capture_output=True, text=True, timeout=8,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
            m = re.search(r"^(https://[^\s/]+)", out or "", re.M)
            url = m.group(1) + "/" if m else ""
        except Exception:
            pass
    _addr.update(at=time.time(), url=url)
    return url


SETUP_PAGE = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Put Waltz on your iPhone</title><style>
body{margin:0;min-height:100vh;display:grid;place-items:center;background:radial-gradient(circle at 30% 15%,#2a1f1a,#14110f 70%);color:#f3ead8;font:16px/1.5 -apple-system,"Segoe UI",Helvetica,Arial,sans-serif}
main{max-width:880px;padding:36px 28px;display:grid;grid-template-columns:auto 1fr;gap:40px;align-items:center}
h1{font:italic 400 38px Georgia,"Times New Roman",serif;margin:0 0 6px}.sub{color:#a89a86;margin:0 0 22px}
.qr{background:#fff;border-radius:22px;padding:16px;box-shadow:0 18px 50px #0008;line-height:0}.qr svg{width:300px;height:300px}
ol{margin:0;padding:0;list-style:none;counter-reset:s}li{counter-increment:s;position:relative;padding:0 0 18px 50px}
li:before{content:counter(s);position:absolute;left:0;top:-2px;width:34px;height:34px;border-radius:50%;background:#c9a45c;color:#1f1b16;font-weight:800;display:grid;place-items:center}
b{color:#e3c88d}.addr{margin-top:6px;font:15px Consolas,monospace;color:#e3c88d;word-break:break-all}
.none{max-width:560px;text-align:center}@media(max-width:760px){main{grid-template-columns:1fr;justify-items:center}}
</style></head><body>%BODY%</body></html>"""


@app.get("/setup")
def phone_setup():
    from html import escape
    url = public_address()
    if not url:
        body = ('<main class="none" style="display:block"><h1>Almost there</h1><p class="sub">Waltz is running, but it has no '
                'address your phone can reach yet. Run <b>start.bat</b> in the Waltz folder again and sign in to '
                '<b>Tailscale</b> when it asks (and click <b>Enable</b> if a second link appears). Then open this page again.</p></main>')
    else:
        try:
            import segno
            qr = '<div class="qr">' + segno.make(url, error="m").svg_inline(scale=10, border=2, dark="#14110f") + "</div>"
        except Exception:                      # (the QR code maker isn't installed yet: the address alone)
            qr = ""
        body = (f'<main>{qr}<div><h1>Put Waltz on your iPhone</h1><p class="sub">About a minute. You only do this once.</p><ol>'
                "<li>Open the iPhone's <b>Camera</b> and point it at the code. Tap the link that pops up.</li>"
                "<li>Log in with your <b>password</b>. It's in the setup window, in <b>Waltz Control</b>, and in "
                "<b>PASSWORD.txt</b> in the Waltz folder.</li>"
                "<li>Tap <b>Share</b> (the square with the arrow), then <b>Add to Home Screen</b>, then <b>Add</b>. "
                "From now on, open Waltz from its icon.</li></ol>"
                f'<p class="sub" style="margin:4px 0 0">No camera? Type this into Safari:</p><div class="addr">{escape(url)}</div></div></main>')
    r = make_response(SETUP_PAGE.replace("%BODY%", body))
    r.headers["Content-Type"] = "text/html; charset=utf-8"
    r.headers["Cache-Control"] = "no-store"
    return r


@app.get("/<path:name>")
def static_files(name):
    resp = send_from_directory(STATIC, name, max_age=0 if name == "sw.js" else 3600)
    return resp


# ======================= control (for the "Tunes" desktop panel) =======================
CONTROL_KEY_FILE = DATA / "control.key"
if not CONTROL_KEY_FILE.exists():
    CONTROL_KEY_FILE.write_text(secrets.token_hex(32), "utf-8")
CONTROL_KEY = CONTROL_KEY_FILE.read_text("utf-8").strip()


@app.post("/api/control/restart")
def control_restart():
    """Only the PC itself can do this: it needs the key stored in data/control.key."""
    if not hmac.compare_digest(request.headers.get("X-Tunes-Key", ""), CONTROL_KEY):
        abort(403)
    RESTART_FILE.write_text(secrets.token_hex(8), "utf-8")   # (you restarted it: grilled cheese mode ends)
    threading.Timer(0.5, lambda: os._exit(0)).start()   # the service starts it again, updated
    return jsonify(ok=True)


def nightly_restart():
    """Running as a service: restart every night at 4 AM so yt-dlp gets updated."""
    started = time.time()
    while True:
        time.sleep(60)
        t = time.localtime()
        if t.tm_hour == 4 and time.time() - started > 3600:
            print(time.strftime("[%Y-%m-%d %H:%M] Nightly restart to update yt-dlp"), flush=True)
            os._exit(0)


# ======================= automatic updates =======================
# Waltz's newest version lives on GitHub (the repository named in service/update_from.txt).
# Every 2 minutes the PC asks GitHub whether there's a newer one. If there is, it copies the
# changed files in and restarts itself. Your music, playlists and password are never touched.
UPDATE_FROM = BASE / "service" / "update_from.txt"
UPDATE_SHA = DATA / "update_sha.txt"
GH_TOKEN = DATA / "github_token.txt"          # only needed if the repository is private
UPDATE_API = os.environ.get("WALTZ_UPDATE_API", "https://api.github.com")
KEEP = ("data/", ".venv/", ".git/")
KEEP_FILES = {"PASSWORD.txt", "service/env.bat", "service/run.bat"}   # run.bat is in use while Waltz runs
last_audio = [0.0]


def update_repo():
    try:
        r = UPDATE_FROM.read_text("utf-8").strip()
    except OSError:
        return ""
    return r if re.fullmatch(r"[\w.-]+/[\w.-]+", r) else ""


update_lock = threading.Lock()
last_changed = []


def check_update(repo):
    with update_lock:
        return _check_update(repo)


def _check_update(repo):
    import zipfile
    last_changed.clear()
    h = {"User-Agent": "waltz-updater", "Accept": "application/vnd.github.sha"}
    if GH_TOKEN.exists():
        h["Authorization"] = "Bearer " + GH_TOKEN.read_text("utf-8").strip()
    r = requests.get(f"{UPDATE_API}/repos/{repo}/commits/main", headers=h, timeout=20)
    if r.status_code != 200:
        return False
    sha = r.text.strip()
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        return False
    have = UPDATE_SHA.read_text("utf-8").strip() if UPDATE_SHA.exists() else ""
    if sha == have:
        return False
    h["Accept"] = "application/vnd.github+json"
    z = requests.get(f"{UPDATE_API}/repos/{repo}/zipball/{sha}", headers=h, timeout=180)
    z.raise_for_status()
    changed = []
    with zipfile.ZipFile(io.BytesIO(z.content)) as zf:
        for info in zf.infolist():
            if info.is_dir() or "/" not in info.filename:
                continue
            rel = info.filename.split("/", 1)[1]          # drop GitHub's "owner-repo-sha/" folder
            parts = rel.split("/")
            if not rel or rel.startswith(KEEP) or rel in KEEP_FILES or ".." in parts or ":" in rel:
                continue
            new = zf.read(info)
            dest = BASE.joinpath(*parts)
            if dest.exists() and dest.read_bytes() == new:
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(dest.name + ".new")
            tmp.write_bytes(new)
            os.replace(tmp, dest)
            changed.append(rel)
    UPDATE_SHA.write_text(sha, "utf-8")
    last_changed.extend(changed)
    if not changed:
        return False
    name, notes = version_info()
    log(f"updated to Waltz {name} ({sha[:7]})" + (f" - {notes}" if notes else "") + ". Changed: " + ", ".join(changed))
    if "requirements.txt" in changed:
        import subprocess
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-r", str(BASE / "requirements.txt")])
    # Only the player page changed: phones pick it up on their own, nothing to restart. (Nor for
    # the instructions and their pictures: README, docs/, GitHub's own settings.)
    return any(not c.startswith(("static/", "docs/", ".github/")) and c != "facts.json" and not c.endswith(".md")
               for c in changed)


def update_now():
    """Check GitHub right away, install what's new and restart into it if needed.
    Gives (state, message): state is "off", "error", "latest", "page" (only the phone's page
    changed) or "restarting"."""
    repo = update_repo()
    if not repo:
        return "off", "Automatic updates are off (service\\update_from.txt is missing)."
    before = version_info()[0]
    try:
        restart = check_update(repo)
    except Exception as e:
        return "error", f"Couldn't reach GitHub: {e}. Waltz keeps running as it is. Try again in a minute."
    name, notes = version_info()
    if not last_changed and name != RUNNING_VERSION:
        # already downloaded by the automatic check, still waiting for a quiet moment to restart
        log(f"restarting into Waltz {name}, as asked")
        threading.Timer(1, lambda: os._exit(0)).start()
        return "restarting", f"Waltz {name} was already downloaded (running: {RUNNING_VERSION}). Restarting Waltz to finish, about 20 seconds..."
    if not last_changed:
        return "latest", f"You already have the newest version: Waltz {name}."
    msg = f"Installed Waltz {name}" + (f" (was {before})" if before != name else "") + "."
    if notes:
        msg += f" What's new: {notes}"
    if restart:
        log("restarting to finish the update, as asked")
        threading.Timer(1, lambda: os._exit(0)).start()
        return "restarting", msg + " Restarting Waltz to finish, about 20 seconds..."
    return "page", msg


@app.post("/api/control/update")
def control_update():
    """Waltz Control's "Update now". Only the PC itself can do this."""
    if not hmac.compare_digest(request.headers.get("X-Tunes-Key", ""), CONTROL_KEY):
        abort(403)
    state, msg = update_now()
    return Response("  " + msg.replace(". Restarting", ".\n  Restarting") + "\n", mimetype="text/plain")


@app.post("/api/update")
def phone_update():
    """The phone's update button (the version badge): the same, from the phone."""
    state, msg = update_now()
    return jsonify(state=state, msg=msg, name=version_info()[0], running=RUNNING_VERSION)


def auto_update():
    time.sleep(20)
    while True:
        repo = update_repo()
        if repo:
            try:
                if check_update(repo):
                    # Restart to finish, but not in the middle of someone's song.
                    waited = 0
                    while time.time() - last_audio[0] < 180 and waited < 1800:
                        time.sleep(15); waited += 15
                    log("restarting to finish the update")
                    os._exit(0)
            except Exception as e:
                log(f"update check didn't work: {e}")
        time.sleep(120)


def keep_awake():
    """Stop Windows from sleeping while Waltz is running."""
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)


if __name__ == "__main__":
    want = os.environ.get("WALTZ_PASSWORD", "").strip()
    if "--set-password" in sys.argv:
        CFG = set_password()
    elif want and (not CFG.get("hash") or hash_pw(want, CFG["salt"]) != CFG["hash"]):
        # Docker: the password from docker-compose.yml (changing it logs out every device)
        salt = secrets.token_hex(16)
        CFG = {**CFG, "salt": salt, "hash": hash_pw(want, salt), "secret": secrets.token_hex(32)}
        CONFIG.write_text(json.dumps(CFG), "utf-8")
        PW_TXT.unlink(missing_ok=True)
        print("  Password set from WALTZ_PASSWORD.", flush=True)
    elif not CFG.get("hash"):
        CFG = make_password()
        if os.environ.get("WALTZ_SHOW_NEW_PASSWORD") == "1":   # Docker: once, in the container's log
            print("  " + PW_TXT.read_text("utf-8").splitlines()[0].strip() + f"   (also in {PW_TXT})", flush=True)
    if "--init" in sys.argv:   # first-time setup only: make the password, then stop
        sys.exit(0)
    # Show the password in the window when run by hand, but never write it into the log.
    if PW_TXT.exists() and os.environ.get("TUNES_SERVICE") != "1":
        print("  " + PW_TXT.read_text("utf-8").splitlines()[0].strip())
        print("  (It's also saved in PASSWORD.txt in this folder.)\n")
    TOKEN = hmac.new(bytes.fromhex(CFG["secret"]), b"tunes-login", "sha256").hexdigest()
    keep_awake()
    if os.environ.get("WALTZ_NO_POT") != "1":
        threading.Thread(target=pot_keeper, daemon=True).start()
    threading.Thread(target=tidy_keeper, daemon=True).start()
    threading.Thread(target=lambda: diary_add(lib_read()[1]), daemon=True).start()   # (plays from before Wrapped)
    try:   # the Waltz app's icon on the PC (Waltz Control > 7 puts the app on the desktop)
        ico = DATA / "waltz.ico"
        if not ico.exists():
            Image.open(STATIC / "icon.png").convert("RGBA").save(ico, sizes=[(256, 256), (64, 64), (48, 48), (32, 32), (16, 16)])
    except Exception:
        pass
    if os.environ.get("WALTZ_DISCORD") != "0" and DISCORD_APP:
        threading.Thread(target=discord_keeper, daemon=True).start()
    if os.environ.get("TUNES_SERVICE") == "1":
        threading.Thread(target=nightly_restart, daemon=True).start()
        threading.Thread(target=auto_update, daemon=True).start()
        threading.Thread(target=share_keeper, daemon=True).start()
        print(time.strftime("[%Y-%m-%d %H:%M] Waltz ") + version_info()[0] + " is running in the background on port " + str(PORT), flush=True)
        if re.search(r"[\\/]OneDrive( - [^\\/]+)?[\\/]", str(BASE)):
            log("Waltz's folder is inside OneDrive, which uploads every song it keeps. "
                "To move it out: Waltz Control > M")
    else:
        print("  Waltz is running. Keep this window open (your PC won't sleep while it is).")
        print("  Ctrl+C to stop.\n")
    try:
        from waitress import serve
        serve(app, host=HOST, port=PORT, threads=32, channel_timeout=300)
    except ImportError:
        app.run(host=HOST, port=PORT, threaded=True)
