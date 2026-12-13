"""Classical music: tells whether a song is a classical piece, and finds its score.

Scores come from the Mutopia Project (mutopiaproject.org): free sheet music, public domain or
Creative Commons, made to be downloaded and shared. Its catalogue is in mutopia.json (made by
tools/mutopia_index.py); a piece's MIDI file is downloaded the first time it's needed and kept."""
import io
import json
import math
import os
import re
import unicodedata
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).parent
_index = None

# Composers whose name alone says "classical". Surnames that are also common elsewhere (Strauss,
# Joplin, Foster, Bach as a band...) need the first name too, so they're written in full.
COMPOSERS = """
albeniz albinoni alkan arensky bach balakirev barber bartok beethoven bellini berlioz bizet boccherini
borodin brahms bruch bruckner busoni buxtehude byrd chopin cimarosa clementi copland corelli couperin
czerny debussy delibes donizetti dowland dukas dvorak elgar faure franck frescobaldi gershwin gesualdo
giuliani glazunov glinka gluck gounod granados grieg handel haydn hindemith holst hummel ibert janacek
kabalevsky khachaturian kodaly kreisler lalo liszt lully mahler mascagni massenet mendelssohn messiaen
monteverdi moszkowski mozart mussorgsky offenbach paganini pachelbel palestrina pergolesi poulenc
prokofiev puccini purcell rachmaninoff rachmaninov rameau ravel respighi rimsky-korsakov rossini
saint-saens satie scarlatti schoenberg schubert schumann scriabin shostakovich sibelius smetana sor
stravinsky sweelinck tallis tartini telemann tchaikovsky vaughan-williams verdi villa-lobos vivaldi
wagner weber widor ysaye carcassi burgmuller diabelli clementi
""".split()
FULL_NAMES = ["johann strauss", "richard strauss", "scott joplin", "stephen foster", "j.s. bach",
              "johann sebastian bach", "c.p.e. bach", "gustav holst", "john field", "erik satie"]
CATALOGUE = re.compile(r"\b(bwv|kv|k|woo|hob|rv|d|s|l|sz|op|opus)\.?\s*(\d+)[a-z]?(?:\s*[,:]?\s*(?:no|nr|n°|#)\.?\s*(\d+))?", re.I)
FORMS = re.compile(r"\b(sonata|sonatina|prelude|fugue|nocturne|etude|étude|mazurka|polonaise|ballade|impromptu|"
                   r"scherzo|concerto|symphony|rhapsody|gymnop|gnossienne|bagatelle|partita|invention|toccata|"
                   r"minuet|menuet|suite|variations|fantasia|fantaisie|rondo|allegro|adagio|andante|largo|"
                   r"presto|requiem|arabesque|clair de lune|moonlight|für elise|fur elise)", re.I)


def plain(s):
    """Lower case, no accents, no fancy quotes: "Für Élise" -> "fur elise"."""
    s = (s or "").replace("’", "'").replace("‘", "'")     # (first: "Verdi’s" must stay "verdi's", not "verdis")
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9#.,\- ]+", " ", s)


def _words(s):
    s = re.sub(r"\b\d+(st|nd|rd|th)\b|\b(first|second|third|fourth|movement|mvt)\b", " ", plain(s))   # which movement: not the piece
    return set(re.findall(r"[a-z]+|\d+", s))


def is_classical(title, artist="", album=""):
    """True when the song looks like a classical piece: a classical composer's name, or a
    catalogue number (BWV 846, K. 545, Op. 27 No. 2...) next to a classical form."""
    text = plain(f"{title} {artist} {album}")
    words = set(re.findall(r"[a-z][a-z\-]+", text))
    if words & set(COMPOSERS) or any(n in text for n in FULL_NAMES):
        return True
    cat = CATALOGUE.search(text)
    strong = cat and cat.group(1).lower() in ("bwv", "kv", "woo", "hob", "rv")
    return bool(strong or (cat and FORMS.search(text)))


def index():
    global _index
    if _index is None:
        d = json.loads((HERE / "mutopia.json").read_text(encoding="utf-8"))
        _index = d
        for p in d["pieces"]:
            # the surname: from "Ludwig van Beethoven", or else the code ("BeethovenLv")
            name = plain(p["n"]).replace(",", " ").split() or [plain(re.sub(r"(?<=[a-z])[A-Z][A-Za-z]{0,3}$", "", p["c"]))]
            p["_who"] = name[-1].strip(".-") if name else ""
            p["_cat"] = _numbers(f"{p['o']} {p['t']} {p['p'].split('/')[1] if '/' in p['p'] else ''}")
            title = re.sub(r"\([^)]*movement[^)]*\)", "", p["t"], flags=re.I) if p["m"].endswith(".zip") else p["t"]
            p["_words"] = _words(title) - STOP           # (a zip holds every movement)
        # rare words ("moonlight") say more than common ones ("sonata")
        df = {}
        for p in d["pieces"]:
            for w in p["_words"]:
                df[w] = df.get(w, 0) + 1
        n = len(d["pieces"])
        d["_idf"] = {w: math.log(n / c) for w, c in df.items()}
    return _index


STOP = set("in of the a and for no op opus major minor sharp flat piano from movement mvt bwv kv k woo hob d s".split())


ROMAN = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6, "vii": 7, "viii": 8, "ix": 9, "x": 10, "xi": 11, "xii": 12}


def _numbers(s):
    """Catalogue numbers in a text: {("op", 27, 2), ("op", 27, None), ("bwv", 846, None)}."""
    out = set()
    s = re.sub(r"\b([OK])(\d)", r"\1 \2", s)                      # Mutopia folders: "O27", "K545"
    # "Op. 3: II. Prelude": the second piece of Op. 3
    s = re.sub(r"\b(op(?:us)?\.?\s*\d+)\s*:\s*(i{1,3}|iv|vi{0,3}|ix|x|xi{1,2})\.(?=\s)",
               lambda m: f"{m.group(1)} No. {ROMAN[m.group(2).lower()]}", s, flags=re.I)
    for kind, num, no in CATALOGUE.findall(plain(s)):
        kind = {"opus": "op", "o": "op", "k": "kv"}.get(kind.lower(), kind.lower())
        out.add((kind, int(num), None))
        if no:
            out.add((kind, int(num), int(no)))
    return out


NICKNAMES = {"turkish march": "alla turca", "rondo alla turca": "alla turca", "four seasons": "",
             "spring": "primavera spring", "winter": "inverno winter", "moonlight sonata": "moonlight sonata 14"}


def find(title, artist="", album="", most=4):
    """The pieces in the catalogue that best fit this song, best first: [(points, piece)]."""
    text = plain(f"{title} {artist} {album}")
    for k, v in NICKNAMES.items():
        if k in text:
            text += " " + v
    words, nums = _words(text) - STOP, _numbers(text)
    idf = index()["_idf"]
    found = []
    for p in index()["pieces"]:
        both = nums & p["_cat"]
        named = p["_who"] and re.search(r"\b" + re.escape(p["_who"]) + r"\b", text)
        if not named and not any(n[0] in ("bwv", "kv", "woo", "hob", "rv") for n in both):
            continue                                              # the composer must be named (or BWV 846...)
        pts = 1.0
        if any(n[2] is not None for n in both):
            pts += 6                                              # same opus and number
        elif both:
            pts += 3
        elif nums and p["_cat"] and {n[0] for n in nums} & {n[0] for n in p["_cat"]}:
            pts -= 2                                              # a different opus
        weight = lambda ws: sum(idf.get(w, 0) for w in ws)
        pts += 5 * weight(words & p["_words"]) / max(weight(p["_words"]), 8)
        inst = plain(p["i"])
        if ("guitar" in inst or "lute" in inst) and not {"guitar", "guitars", "lute"} & words:
            pts -= 1.5                                            # a guitar duo of a piano piece, say
        if pts >= 2.5:
            found.append((round(pts, 2), p))
    found.sort(key=lambda f: -f[0])
    return found[:most]


def midis(piece, cache_dir, fetch=None):
    """The piece's MIDI file(s) as bytes: one, or one per movement. Downloaded once, then kept."""
    cache = Path(cache_dir) / piece["p"]
    if cache.exists() and any(cache.glob("*.mid")):
        return [(f.stem, f.read_bytes()) for f in sorted(cache.glob("*.mid"))]
    url = index()["source"] + piece["p"] + "/" + piece["m"]
    data = (fetch or _get)(url)
    files = []
    if piece["m"].endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            seen = set()
            for name in sorted(z.namelist()):
                if name.lower().endswith((".mid", ".midi")):
                    b = z.read(name)
                    if b not in seen:                             # (paper-size copies are the same)
                        seen.add(b); files.append((Path(name).stem, b))
    else:
        files.append((Path(piece["m"]).stem, data))
    cache.mkdir(parents=True, exist_ok=True)
    for name, b in files:
        (cache / f"{name}.mid").write_bytes(b)
    return files


def pdf(piece, midi_name, cache_dir, fetch=None):
    """The printed score (PDF) of the piece, or of the movement whose MIDI file is midi_name.
    Mutopia keeps A4 and US-letter copies next to the MIDI: name-a4.pdf, or for a piece with
    several files, name-a4-pdfs.zip. Downloaded once, then kept."""
    cache = Path(cache_dir) / piece["p"]
    keep = cache / f"{midi_name}.pdf"
    if keep.exists():
        return keep.read_bytes()
    base = index()["source"] + piece["p"] + "/"
    get = fetch or _get
    if piece["m"].endswith(".zip"):
        stem = piece["m"][:-len("-mids.zip")]
        tries = [f"{stem}-a4-pdfs.zip", f"{stem}-let-pdfs.zip"]
    else:
        stem = piece["m"][:-len(".mid")]
        tries = [f"{stem}-a4.pdf", f"{stem}-let.pdf", f"{stem}.pdf"]
    data, last = None, None
    for name in tries:
        try:
            data = get(base + name)
            break
        except Exception as e:
            last = e
    if data is None:
        raise last or OSError("no PDF")
    if data[:2] == b"PK":                                     # one PDF per movement: the matching one
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = [n for n in z.namelist() if n.lower().endswith(".pdf")]
            if not names:
                raise OSError("no PDF in the zip")
            plain_ = lambda n: re.sub(r"[-_.](a4|let|letter)$", "", Path(n).stem.lower())
            want = re.sub(r"[-_.](a4|let|letter)$", "", midi_name.lower())
            common = lambda n: len(os.path.commonprefix([plain_(n), want])) + (100 if plain_(n) == want else 0)
            data = z.read(max(names, key=common))
    cache.mkdir(parents=True, exist_ok=True)
    keep.write_bytes(data)
    return data


# YouTube channels that post classical recordings with the printed score moving along with them
SCORE_CHANNELS = {"incipitsify", "gerubach", "score follower", "scorefollower"}
SCORE_WORDS = re.compile(r"[(\[][^)\]]*\b(score|sheet music)\b[^)\]]*[)\]]|\b(with|w/)\s+(the\s+)?(full\s+)?score\b|"
                         r"\bscore video\b|\bsheet music\b", re.I)
NOT_SCORE = re.compile(r"\b(tutorial|synthesia|lesson|easy|how to play|piano cover|midi)\b", re.I)


def score_video(title, channel):
    """True for a video of a recording with its printed score shown along with it."""
    ch = re.sub(r"\s*-\s*topic$", "", plain(channel)).strip()
    if ch in SCORE_CHANNELS:
        return True
    return bool(SCORE_WORDS.search(title or "")) and not NOT_SCORE.search(title or "")


# Well-known piano YouTubers (piano only, beautifully recorded): their videos of a piece come
# first in classical searches. Names as plain() writes them.
PIANO_CHANNELS = {"rousseau", "patrik pietschmann", "tiffany poon", "valentina lisitsa", "paul barton",
                  "lord vinheteiro", "kassia", "pianella piano", "jacob s piano", "peter bence", "nahre sol",
                  "vikingur olafsson", "lang lang", "yuja wang", "kimiko ishizaka", "cateen", "marasy8",
                  "animenz piano sheets", "fonzi m", "costantino carrara", "jova musique", "sheet music boss"}


def piano_channel(channel):
    ch = re.sub(r"\s*-\s*topic$", "", plain(channel)).strip()
    return ch in PIANO_CHANNELS or ch.replace("official", "").strip() in PIANO_CHANNELS


def fits(title, q):
    """True when a video's title is the piece searched for: the composer (if one was named),
    the same catalogue numbers, and the kind of piece."""
    query, text = plain(q), " ".join(ALIASES.get(w, w) or w for w in plain(title).split())
    who = set(re.findall(r"[a-z][a-z\-]+", query)) & set(COMPOSERS)
    if who and not any(re.search(rf"\b{re.escape(w)}\b", text) for w in who):
        return False
    nums, theirs = _numbers(q), _numbers(title)
    for n in nums:
        if n not in theirs and not (n[2] is None and any(m[:2] == n[:2] for m in theirs)):
            return False
    forms = set(re.findall(FORM_WORDS, query))
    if forms and not any(f in text for f in forms):
        return False
    words = _words(q) - set(who) - _words("op no in major minor flat sharp the a of and piano")
    return not words or len(words & _words(title)) >= max(1, len(words) // 2)


# ---- searching for classical music ----
# Short and misspelt names people type, and the full name to search for
ALIASES = {"rach": "rachmaninoff", "rachmaninov": "rachmaninoff", "rachmaninof": "rachmaninoff", "rachmaninow": "rachmaninoff",
           "tchaik": "tchaikovsky", "tchaikovski": "tchaikovsky", "tschaikowsky": "tchaikovsky", "chaikovsky": "tchaikovsky",
           "shosty": "shostakovich", "debusy": "debussy", "debussey": "debussy", "beethovan": "beethoven", "beetoven": "beethoven",
           "betoven": "beethoven", "bethoven": "beethoven", "mozzart": "mozart", "chopan": "chopin", "choppin": "chopin",
           "vivaldy": "vivaldi", "shubert": "schubert", "shumann": "schumann", "mendelsohn": "mendelssohn", "sati": "satie",
           "brahm": "brahms", "lizst": "liszt", "list": None, "dvorák": "dvorak", "faurè": "faure", "haendel": "handel"}
FORM_WORDS = (r"prelude|etude|étude|nocturne|waltz|valse|mazurka|polonaise|impromptu|ballade|scherzo|sonata|sonatina|"
              r"symphony|concerto|rhapsody|gymnop[eé]die|gnossienne|invention|fugue|partita|suite|variations|bagatelle|"
              r"string quartet|quartet|trio|serenade|romance|hungarian dance|slavonic dance|song without words")
FORM_NUMS = re.compile(rf"\b({FORM_WORDS})s?\s+(?:no\.?\s*)?(\d+)(?:\s*(?:,|/|-|no\.?|nr\.?|n\.?)?\s*(\d+))?\b(?!\s*(?:st|nd|rd|th)\b)", re.I)
# well-known performers: their recordings come first when they fit equally well
PERFORMERS = """rubinstein horowitz ashkenazy argerich zimerman pollini gould barenboim kissin trifonov yuja-wang lang-lang
brendel kempff perahia schiff uchida seong-jin-cho olafsson grimaud richter gilels arrau larrocha thibaudet lugansky
karajan bernstein berliner-philharmoniker wiener-philharmoniker kleiber abbado rattle dudamel muti perlman mutter
hilary-hahn yo-yo-ma du-pre joshua-bell marriner pinnock gardiner hewitt grosvenor yunchan-lim lisiecki pires lupu
rostropovich oistrakh heifetz solti haitink jansons nezet-seguin""".split()
JUNK = re.compile(r"\b(relax\w*|sleep\w*|study\w*|lo-?fi|8[- ]?bit|ringtone|meditation|baby|babies|music box|hours?|loop|"
                  r"remix|trap|cover|easy|tutorial|karaoke|spa|focus|chill|bgm|epic version|slowed|sped up|reverb)\b", re.I)

# Pieces people search for by name alone, and who wrote them ("fur elise" -> beethoven)
FAMOUS = {"fur elise": "beethoven", "moonlight sonata": "beethoven", "pathetique": "beethoven", "ode to joy": "beethoven",
          "clair de lune": "debussy", "arabesque": "debussy", "golliwog": "debussy",
          "gymnopedie": "satie", "gnossienne": "satie", "la campanella": "liszt", "liebestraum": "liszt",
          "hungarian rhapsody": "liszt", "un sospiro": "liszt", "canon in d": "pachelbel", "turkish march": "mozart",
          "rondo alla turca": "mozart", "eine kleine nachtmusik": "mozart", "lacrimosa": "mozart",
          "flight of the bumblebee": "rimsky-korsakov", "winter wind": "chopin", "revolutionary etude": "chopin",
          "fantaisie impromptu": "chopin", "fantasie impromptu": "chopin", "raindrop prelude": "chopin",
          "minute waltz": "chopin", "heroic polonaise": "chopin", "black key etude": "chopin", "aeolian harp": "chopin",
          "ocean etude": "chopin", "butterfly etude": "chopin", "the entertainer": "scott joplin",
          "maple leaf rag": "scott joplin", "rhapsody in blue": "gershwin", "the four seasons": "vivaldi",
          "air on the g string": "bach", "goldberg variations": "bach", "toccata and fugue": "bach",
          "jesu joy": "bach", "swan lake": "tchaikovsky", "nutcracker": "tchaikovsky", "dance of the sugar plum": "tchaikovsky",
          "bolero": "ravel", "pavane": "faure", "boléro": "ravel", "in the hall of the mountain king": "grieg",
          "morning mood": "grieg", "la valse": "ravel", "jeux d eau": "ravel", "traumerei": "schumann",
          "rach 2": "rachmaninoff", "rach 3": "rachmaninoff", "pictures at an exhibition": "mussorgsky",
          "danse macabre": "saint-saens", "carnival of the animals": "saint-saens",
          "spring waltz": "chopin", "nocturne in e flat": "chopin", "etude op 10": "chopin", "transcendental etude": "liszt",
          "mephisto waltz": "liszt", "funeral march": "chopin", "the planets": "holst", "new world symphony": "dvorak"}


def search_text(q):
    """A classical search as YouTube Music understands it best: "rach prelude 3 2" ->
    "rachmaninoff Prelude Op. 3 No. 2". Other searches come back as they are."""
    words = q.split()
    fixed = [ALIASES.get(plain(w).strip(".,"), w) or w for w in words]
    out = " ".join(fixed)
    if not is_classical(out):
        p = plain(out).replace("'", " ")
        who = next((c for name, c in FAMOUS.items() if re.search(rf"\b{re.escape(plain(name))}", p)), None)
        if who:
            out = f"{who} {out}"
    if not is_classical(out):
        return q
    out = re.sub(r"\b(bwv|kv|k|woo|hob|rv|d)\.?\s*(\d+)", lambda m: ("K." if m.group(1).lower() in ("k", "kv") else m.group(1).upper()) + " " + m.group(2), out, flags=re.I)
    out = re.sub(r"\bop(?:us)?\.?\s*(\d+)\s*,?\s*(?:no|nr|n)\.?\s*(\d+)", r"Op. \1 No. \2", out, flags=re.I)
    out = re.sub(r"\bop(?:us)?\.?\s*(\d+)\b(?!\s*No\.)", r"Op. \1", out, flags=re.I)
    if not re.search(r"\bop\.|\bno\.|\bbwv\b|\bk\.", out, re.I):        # "prelude 3 2" -> "Prelude Op. 3 No. 2"
        out = FORM_NUMS.sub(lambda m: f"{m.group(1).title()} Op. {m.group(2)} No. {m.group(3)}" if m.group(3)
                            else f"{m.group(1).title()} No. {m.group(2)}", out, count=1)
    return out


def rank(songs, q):
    """Classical results in the order that fits the search best: the right composer and piece
    (same opus and number), well-known performers, and no "relaxing music for sleep" compilations,
    remixes or covers (unless that's what was asked for). Otherwise YouTube Music's own order."""
    query = plain(q)
    who = [w for w in set(re.findall(r"[a-z][a-z\-]+", query)) & set(COMPOSERS)]
    nums = _numbers(q)
    plain_no = re.findall(r"\bno\.?\s*(\d+)", query) if not nums else []
    forms = set(re.findall(FORM_WORDS, query))
    want_junk = bool(JUNK.search(query))

    def points(item):
        i, t = item
        raw = f"{t.get('title')} {t.get('album')}"
        text = plain(raw)
        everything = " ".join(ALIASES.get(w, w) or w for w in plain(f"{t.get('title')} {t.get('artist')} {t.get('album')}").split())
        pts = -0.05 * i
        if who:
            pts += 3 if any(re.search(rf"\b{re.escape(w)}\b", everything) for w in who) else -2
        theirs = _numbers(raw)
        for n in nums:
            if n in theirs:
                pts += 4 if n[2] is not None else 2
            elif any(m[0] == n[0] and m[1] != n[1] for m in theirs):
                pts -= 4                                              # another opus: another piece
            elif n[2] is not None and any(m[0] == n[0] and m[1] == n[1] and m[2] not in (None, n[2]) for m in theirs):
                pts -= 4                                              # same opus, another number
        for no in plain_no:
            got = re.findall(r"\bno\.?\s*(\d+)", text)
            pts += 2 if no in got else -2 if got else 0
        pts += sum(1 for f in forms if f in text)
        if not want_junk and JUNK.search(everything):
            pts -= 5
        if re.search(r"\b(arr\.|arranged|transcri|for guitar|guitar version|for violin and|for cello and)", everything) \
                and not re.search(r"\b(arr|arranged|transcri|guitar|violin|cello)", query):
            pts -= 4                                                  # an arrangement, not the original
        artist = plain(t.get("artist")).replace(" ", "-")
        if any(p in artist for p in PERFORMERS):
            pts += 2
        if 0 < (t.get("duration") or 0) < 60:
            pts -= 3
        return pts
    return [t for _, t in sorted(enumerate(songs), key=lambda it: -points(it))]


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Waltz music player"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read(5 * 1024 * 1024)
