"""Builds classical/mutopia.json: the catalogue of the Mutopia Project (free, public-domain and
Creative Commons sheet music, mutopiaproject.org), so the PC can find a piece's score by its title.

Run from a checkout of github.com/MutopiaProject/MutopiaProject:
    python tools/mutopia_index.py path/to/MutopiaProject
Only the title, composer, opus and where the MIDI file is are kept; the PC downloads a piece's
MIDI from mutopiaproject.org the first time it's needed."""
import json
import re
import sys
from pathlib import Path

FIELDS = ("mutopiatitle", "title", "mutopiacomposer", "composer", "mutopiaopus", "opus",
          "mutopiainstrument", "instrument", "style")
NOT_CLASSICAL = {"Folk", "Hymn", "Jazz", "Popular", "Song", "Rock", "Blues"}


def header(text):
    out = {}
    for f in FIELDS:
        m = re.search(r"^\s*" + f + r"\s*=\s*(\"(?:[^\"\\]|\\.)*\"|\\markup\s*\{.*?\}\s*$)", text, re.M)
        if m and f not in out:
            v = m.group(1)
            v = " ".join(re.findall(r'"((?:[^"\\]|\\.)*)"', v)) if v.startswith("\\markup") else v[1:-1]
            v = re.sub(r"\\[a-z-]+|[{}]|#'?\S+", " ", v)
            v = re.sub(r"\s*\(\s*(c\.\s*)?\d{3,4}.*?\)", "", v)        # the dates after a name
            out[f] = re.sub(r"\s+", " ", v).strip()
    return out


def main(root):
    root = Path(root) / "ftp"
    pieces = []
    for comp in sorted(p for p in root.iterdir() if p.is_dir()):
        for ly in sorted(comp.rglob("*.ly")):
            d = ly.parent
            if d.name.endswith("-lys"):
                piece, midi = d.parent, d.parent.name + "-mids.zip"
            else:
                piece, midi = d, ly.stem + ".mid"
            h = header(ly.read_text(errors="replace"))
            if "mutopiacomposer" not in h or h.get("style") in NOT_CLASSICAL or h["mutopiacomposer"] in ("Anonymous", "Traditional"):
                continue
            if any(p["p"] == piece.relative_to(root).as_posix() for p in pieces[-12:]):
                continue                                    # (one entry per piece)
            pieces.append({
                "p": piece.relative_to(root).as_posix(),
                "m": midi,
                "t": h.get("mutopiatitle") or h.get("title", ""),
                "c": h["mutopiacomposer"],
                "n": h.get("composer", ""),
                "o": h.get("mutopiaopus") or h.get("opus", ""),
                "i": h.get("mutopiainstrument") or h.get("instrument", ""),
                "s": h.get("style", ""),
            })
    out = Path(__file__).resolve().parent.parent / "classical" / "mutopia.json"
    out.write_text(json.dumps({"source": "https://www.mutopiaproject.org/ftp/", "pieces": pieces},
                              ensure_ascii=False, separators=(",", ":")))
    print(len(pieces), "pieces ->", out, out.stat().st_size // 1024, "KB")


if __name__ == "__main__":
    main(sys.argv[1])
