"""Printed sheet music: turns a score's PDF into page pictures, and finds where every bar is on them,
so the player can move a line through the music as it plays.

Finding the bars: staff lines are the long rows of ink; five evenly spaced make a staff. Staves
joined by a line at their left edge make one system (the two staves of a piano part, say). A bar
line is a thin vertical line that crosses the whole system, with no note head beside it (which is
how it differs from a note's stem)."""
import numpy as np

NEAR = 0.25
WIDTH = 1240          # page pictures this many pixels wide (A4 at about 150 dpi)


def render(pdf):
    """Each page as a grey picture WIDTH wide, to find the bars on: [(width, height, grey array)].
    (Bar places are in these pixels; the pictures themselves aren't kept.)"""
    import pymupdf
    pages = []
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        for page in doc:
            zoom = WIDTH / page.rect.width
            pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csGRAY, alpha=False)
            g = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.stride)[:, :pix.width]
            pages.append((pix.width, pix.height, g.copy()))
    return pages


def page_png(pdf_path, n, width):
    """Page n (from 0) drawn from the PDF, `width` pixels wide: sharp at the phone's own screen
    size, and small (16 shades of grey are plenty for printed music)."""
    import io
    import pymupdf
    from PIL import Image
    with pymupdf.open(str(pdf_path)) as doc:
        page = doc[n]
        zoom = width / page.rect.width
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csGRAY, alpha=False)
        im = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    out = io.BytesIO()
    im.quantize(16).save(out, "PNG", optimize=True)
    return out.getvalue()


def _runs(mask):
    """Start and end (exclusive) of each run of True."""
    d = np.diff(np.concatenate([[0], mask.astype(np.int8), [0]]))
    return list(zip(np.where(d == 1)[0], np.where(d == -1)[0]))


def staves(dark):
    """[(top, bottom, line gap, left, right)] for each staff on the page."""
    h, w = dark.shape
    rows = dark.mean(1)
    # staff lines run (nearly) the whole width; ledger lines under many chords can add up too, but less
    lines = [(a + b - 1) / 2 for a, b in _runs(rows > max(0.25, 0.55 * rows.max())) if b - a <= 6]
    out, i = [], 0
    while i + 4 < len(lines):
        five = lines[i:i + 5]
        gaps = np.diff(five)
        if 4 <= gaps.mean() <= 40 and gaps.max() - gaps.min() <= max(2, 0.2 * gaps.mean()):
            band = lambda y: dark[max(0, int(y) - 1):int(y) + 3].any(0)        # (a line can be 2 px thick)
            r = band(five[0]) & band(five[2]) & band(five[4])
            xs = np.where(r)[0]
            if len(xs):
                out.append((five[0], five[4], gaps.mean(), int(xs.min()), int(xs.max())))
                i += 5
                continue
        i += 1
    return out


def systems(dark):
    """[{"top", "bottom", "left", "right", "bars": [x...]}] in page order."""
    st = staves(dark)
    groups = []
    for s in st:
        if groups:
            p = groups[-1][-1]
            x, sp = min(s[3], p[3]), s[2]
            gap = dark[int(p[1]):int(s[0]) + 1, max(0, int(x - 3 * sp)):int(x + 2 * sp)]   # a line joining them at the left
            if gap.size and gap.mean(0).max() > 0.9:
                groups[-1].append(s); continue
        groups.append([s])
    out = []
    for g in groups:
        top, bottom, sp = g[0][0], g[-1][1], np.mean([s[2] for s in g])
        left, right = min(s[3] for s in g), max(s[4] for s in g)
        per = [_staff_bars(dark, st_, sp) for st_ in g]
        bars = []
        for x in per[0]:
            if all(any(abs(x - y) <= 2 for y in other) for other in per[1:]):
                if bars and x - bars[-1] < 1.5 * sp:                   # double and final bar lines: one
                    bars[-1] = x
                else:
                    bars.append(x)
        bars = [x for x in bars if x - left > 1.5 * sp]                  # (the line at the start of the system)
        out.append({"top": float(top), "bottom": float(bottom), "left": left, "right": right, "sp": float(sp), "bars": bars})
    return out


def _staff_bars(dark, staff, sp):
    """Where a thin line crosses the whole staff with no note head beside it."""
    t, b = int(round(staff[0])) - 1, int(round(staff[1])) + 2
    full = dark[t:b].mean(0) >= 0.92
    rows = np.arange(t, b)
    lines = np.array([staff[0] + k * staff[2] for k in range(5)])
    off_lines = np.abs(rows[:, None] - lines[None, :]).min(1) > 1.5
    k = max(1, int(sp))
    out = []
    for a, e in _runs(full):
        if e - a > 1.2 * sp:
            continue
        near = 0.0
        for lo, hi in ((a - int(0.8 * sp), a - 1), (e + 1, e + int(0.8 * sp))):   # a stem's head touches it
            box = dark[t:b, max(0, lo):max(0, hi)][off_lines].astype(np.float32)
            if box.size and len(box) >= k:
                near = max(near, float(np.convolve(box.mean(1), np.ones(k) / k, "valid").max()))
        if near <= NEAR:                                              # (a head, even a hollow one, is more ink)
            out.append((a + e - 1) / 2)
    return out


def layout(pages):
    """The bars of every page, in order: [{"page", "top", "bottom", "x0", "x1"}] (page pixels)."""
    bars = []
    for n, (w, h, g) in enumerate(pages):
        for i, s in enumerate(systems(g < 140)):
            # the first bar of a system starts after its clef and key signature
            start = s["left"] + min(7 * s["sp"], (s["bars"][0] - s["left"]) * 0.5 if s["bars"] else 7 * s["sp"])
            edges = [start] + s["bars"]
            if s["right"] - edges[-1] > 3 * s["sp"]:
                edges.append(s["right"])
            for a, b in zip(edges, edges[1:]):
                bars.append({"page": n, "top": round(s["top"] - 2 * s["sp"]), "bottom": round(s["bottom"] + 2 * s["sp"]),
                             "x0": round(a), "x1": round(b)})
    return bars


def pick_bars(bars, sc):
    """The score's bar times (from its MIDI file) that fit the printed page: with no pickup, or the
    pickup whose bars hold as many notes as the first line of music shows (a bar with fewer notes is
    drawn narrower; a pickup of two notes is a narrow first bar)."""
    first = [b for b in bars if b["page"] == bars[0]["page"] and b["top"] == bars[0]["top"]] if bars else []
    if len(first) < 3 or not sc.get("alt"):
        return sc["bars"]
    widths = np.array([b["x1"] - b["x0"] for b in first], float)
    on = np.array(sc["onsets"])

    def misfit(times):
        t = list(times[:len(first) + 1])
        if len(t) < len(first) + 1:
            return float("inf")
        counts = np.array([((on >= a - 1e-3) & (on < b - 1e-3)).sum() for a, b in zip(t, t[1:])], float)
        a = np.vstack([counts, np.ones_like(counts)]).T            # width = notes x a + b, as near as can be
        fit, *_ = np.linalg.lstsq(a, widths, rcond=None)
        if fit[0] <= 0:
            return float("inf")
        return float(np.abs(a @ fit - widths).mean() / widths.mean())
    if widths[0] > 0.65 * widths[1]:
        return sc["bars"]                                          # the first bar isn't a narrow one: no pickup
    def first_two(times):
        return [((on >= a - 1e-3) & (on < b - 1e-3)).sum() for a, b in zip(times[:2], times[1:3])]
    fits = [t for t in sc["alt"] if len(t) > 2 and 0 < first_two(t)[0] < first_two(t)[1]]
    if not fits:
        return sc["bars"]
    best = min(fits, key=misfit)
    return best if misfit(best) < 0.8 * misfit(sc["bars"]) else sc["bars"]


def timing(bars, midi_bars, start, stop, end):
    """Gives each bar on the page its time in the recording (t0, t1). midi_bars: the bar times of
    the score's MIDI file (its own tempo, 0..end), if there is one; the score is spread over the
    music in the recording (start..stop seconds)."""
    n = len(bars)
    if not n:
        return bars
    k = (stop - start) / end if end and stop > start else 0
    if midi_bars and k:
        mb = list(midi_bars) + [end]
        # the same number of bars: each takes its own time; else (repeats played twice, say) in step
        m = len(mb) - 1
        idx = np.arange(n + 1) * m / n
        if n > 1 and m > 1:                     # the first bar exactly (a pickup is short), the rest in step
            idx = np.concatenate([[0], 1 + np.arange(n) * (m - 1) / (n - 1)])
        times = np.interp(idx, np.arange(len(mb)), mb)
        edges = [start + t * k for t in times]
    else:
        edges = list(np.linspace(start, stop, n + 1))
    for b, a, e in zip(bars, edges, edges[1:]):
        b["t0"], b["t1"] = round(float(a), 3), round(float(e), 3)
    return bars
