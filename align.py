"""Lines a score (from a MIDI file) up with a recording of it.

Performers speed up, slow down and pause, so the score's own timing never matches. Both are turned
into a "which notes sound now" picture (12 pitch classes, 10 times a second), and dynamic time
warping finds the best path through both; each score note is then moved to its place in the
recording, and finally nudged onto the matching note the PC heard in the recording, if any."""
import numpy as np

FPS = 20


def audio_chroma(x, sr):
    n, hop = 4096, sr // FPS
    count = max(0, (len(x) - n) // hop)
    freqs = np.fft.rfftfreq(n, 1 / sr)
    use = (freqs > 50) & (freqs < 4200)
    pc = (np.round(12 * np.log2(freqs[use] / 440)) + 69).astype(int) % 12
    window = np.hanning(n).astype("float32")
    out = np.zeros((count, 12))
    for a in range(0, count, 1024):
        idx = (np.arange(a, min(count, a + 1024)) * hop)[:, None] + np.arange(n)
        mag = np.log1p(100 * np.abs(np.fft.rfft(x[idx] * window, axis=1))[:, use])
        for k in range(12):
            out[a:a + len(idx), k] = mag[:, pc == k].sum(1)
    return out


def score_chroma(notes, length, vmax=127):
    """Notes -> 24 numbers per frame: the 12 pitch classes sounding (fading like a piano), and
    the 12 pitch classes that start right then (what makes the timing exact)."""
    out = np.zeros((int(length * FPS) + 3, 24))
    for st, ln, p, v, *_ in notes:
        a, b = int(st * FPS), int((st + max(ln, 0.1)) * FPS) + 1
        t = np.arange(b - a) / FPS
        w = max(v, 1) / vmax
        out[a:b, p % 12] += w * np.exp(-1.2 * t)
        out[a:a + 2, 12 + p % 12] += 1.5 * w * np.array([1, 0.5])[:len(out[a:a + 2])]
    return out


def _norm(c):
    return c / (np.linalg.norm(c, axis=1, keepdims=True) + 1e-3)


def warp(score, audio):
    """Best path from the score's frames to the recording's. The recording may have silence or
    applause at either end. Returns (frame map: score frame -> recording frame, match 0-1)."""
    S, A = _norm(score).astype(np.float32), _norm(audio).astype(np.float32)
    cost = 1 - S @ A.T                                            # (score frames, audio frames)
    n, m = cost.shape
    inf = np.float32(1e18)
    D = np.full((n, m), inf, np.float32)
    back = np.zeros((n, m), np.int8)
    D[0] = cost[0]                                                 # may start anywhere in the recording
    if n > 1:
        D[1, 1:] = cost[1, 1:] + D[0, :-1]
    for i in range(1, n):
        opts = np.full((3, m), inf, np.float32)
        opts[0, 1:] = D[i - 1, :-1]                                # one step in both
        opts[1, 2:] = D[i - 1, :-2]                                # the recording goes faster
        if i > 1:
            opts[2, 1:] = D[i - 2, :-1]                            # the recording goes slower
        best = opts.argmin(0)
        D[i] = cost[i] + opts[best, np.arange(m)]
        back[i] = best
    j = int(np.argmin(D[-1] / n))                                  # may end anywhere too
    path, i = [], n - 1
    while i >= 0 and j >= 0:
        path.append((i, j))
        step = back[i, j]
        if i == 0:
            break
        i, j = (i - 1, j - 1) if step == 0 else (i - 1, j - 2) if step == 1 else (i - 2, j - 1)
    path.reverse()
    si, aj = np.array(path).T
    frame_map = np.interp(np.arange(n), si, aj)
    match = float(1 - cost[si, aj].mean())
    return frame_map, match


def warp_near(score, audio, guide, width):
    """The same as warp, at full detail but only within `width` frames of a rough path
    (guide: score frame -> recording frame), so a long piece needs little memory."""
    S, A = _norm(score).astype(np.float32), _norm(audio).astype(np.float32)
    n, m = len(S), len(A)
    B = min(m, 2 * width + 1)
    starts = np.clip(np.round(guide).astype(int) - width, 0, m - B)
    inf = np.float32(1e18)
    D = np.full((n, B), inf, np.float32)
    back = np.zeros((n, B), np.int8)
    cols = np.arange(B)

    def prev(i, absolute):           # D[i] at these recording frames (inf outside its band)
        k = absolute - starts[i]
        ok = (k >= 0) & (k < B)
        out = np.full(len(absolute), inf, np.float32)
        out[ok] = D[i, k[ok]]
        return out
    D[0] = 1 - A[starts[0]:starts[0] + B] @ S[0]
    for i in range(1, n):
        a = starts[i] + cols
        c = 1 - A[starts[i]:starts[i] + B] @ S[i]
        opts = np.stack([prev(i - 1, a - 1), prev(i - 1, a - 2), prev(i - 2, a - 1) if i > 1 else np.full(B, inf, np.float32)])
        best = opts.argmin(0)
        D[i] = c + opts[best, cols]
        back[i] = best
    j = starts[-1] + int(np.argmin(D[-1]))
    path, i, total = [], n - 1, 0.0
    while i >= 0:
        path.append((i, j))
        total += 1 - float(A[j] @ S[i])
        if i == 0:
            break
        step = back[i, j - starts[i]]
        i, j = (i - 1, j - 1) if step == 0 else (i - 1, j - 2) if step == 1 else (i - 2, j - 1)
        if j < 0:
            break
    path.reverse()
    si, aj = np.array(path).T
    return np.interp(np.arange(n), si, aj), 1 - total / len(path)


def align(score, x, sr, heard=None):
    """score: midi.read() result. x: the recording (mono floats at sr). heard: notes the PC read
    from the recording (optional). Returns the score's notes and bar lines in recording time."""
    end = max(st + ln for st, ln, *_ in score["notes"])
    if heard:   # compare like with like: the notes the PC heard, drawn the same way as the score
        length = max(h[0] + h[1] for h in heard) + 1
        ac = score_chroma(heard, max(length, len(x) / sr), 99)[:int(len(x) / sr * FPS)]
    else:
        a = audio_chroma(x, sr)
        ac = np.hstack([a, np.vstack([np.zeros((1, 12)), np.maximum(0, np.diff(a, axis=0))])])
    # first stretch the score to the length of the music in the recording (MIDI files keep the
    # marked tempo, which can be far from the performer's), then let the warping do the rest
    level = ac.sum(1)
    on = np.where(level > 0.25 * np.median(level[level > 0]) if (level > 0).any() else level > 0)[0]
    first, last = (on[0], on[-1]) if len(on) else (0, len(ac) - 1)
    k = max(0.2, min(5.0, (last - first) / FPS / end))
    notes = [[st * k, ln * k, *rest] for st, ln, *rest in score["notes"]]
    sc = score_chroma(notes, end * k)
    # A long piece is matched in coarser steps, so it never needs much memory (a 10-minute piece
    # at full detail would take gigabytes); the notes are then put exactly on what the PC heard.
    step = max(1, int(np.ceil(np.sqrt(len(sc) * len(ac) / 6e6))))
    pool = lambda c: c[:len(c) // step * step].reshape(-1, step, c.shape[1]).sum(1) if step > 1 else c
    frame_map, match = warp(pool(sc), pool(ac))
    if step > 1:   # then the exact path, near the rough one
        rough = np.interp(np.arange(len(sc)) / step, np.arange(len(frame_map)), frame_map) * step + (step - 1) / 2
        frame_map, match = warp_near(sc, ac, rough, 3 * step + 10)
    to_rec = lambda t: float(np.interp(t * k * FPS, np.arange(len(frame_map)), frame_map)) / FPS
    by_pitch = {}
    for h in heard or []:
        by_pitch.setdefault(h[2], []).append(h[0])
    out = []
    for st, ln, p, v, tr in score["notes"]:
        a, b = to_rec(st), to_rec(st + ln)
        near = [t for t in by_pitch.get(p, []) if abs(t - a) < 0.15]   # what the PC heard nearby
        if near:
            shift = min(near, key=lambda t: abs(t - a)) - a
            a, b = a + shift, b + shift
        out.append([round(a, 3), round(max(0.05, b - a), 3), p, int(v / 127 * 99), tr])
    out.sort()
    bars = [round(to_rec(t), 3) for t in score["bars"] if t <= end]
    return {"notes": out, "bars": bars, "key": score["key"], "hands": score["tracks"] >= 2, "match": round(match, 3),
            "hits": impacts(out, x, sr)}


FF = 100    # MIDI loudness of ff: MuseScore writes f 96, ff 112, fff 126; LilyPond f 95, ff 101, fff 107


def impacts(notes, x, sr, marked=None):
    """Which moments get an impact frame: the aggressive chords. notes: lined-up score notes
    [start s, length s, MIDI note, loudness 0-99, ...]. Returns [[time s, strength 0-1]].

    A chord counts when the score marks it ff or louder (or accents it that hard) AND the
    recording really is loud there. A score with no loudness marks at all leaves it to the
    recording: the loudest chords that jump out of what comes before them."""
    hop = max(1, sr // 100)                                       # loudness 100 times a second
    m = len(x) // hop
    if not notes or m < 10:
        return []
    rms = np.sqrt(np.mean(x[:m * hop].reshape(m, hop).astype(np.float64) ** 2, axis=1))
    db = 20 * np.log10(rms + 1e-6)
    peak = np.percentile(db[db > db.max() - 60], 97)              # the recording's loud level
    loud_at = lambda t: db[int(t * 100) + np.arange(-2, 16)].max() if 2 <= t * 100 < m - 16 else -99.0
    context = lambda t: np.median(db[max(0, int(t * 100) - 300):max(1, int(t * 100) - 10)]) if t * 100 > 20 else -99.0

    chords, cur = [], []
    for n in sorted(notes):
        if cur and n[0] - cur[0][0] > 0.05:
            chords.append(cur); cur = []
        cur.append(n)
    if cur:
        chords.append(cur)
    ff = FF / 127 * 99
    levels = {n[3] for n in notes}
    if marked is None:
        marked = len(levels) >= 3                                  # the score has loudness marks
    if not marked:   # only the loudest tenth of the chords can count
        top = np.percentile([loud_at(ch[0][0]) for ch in chords], 90)
    out, last = [], -9.0
    for ch in chords:
        t, v = ch[0][0], max(n[3] for n in ch)
        rel = loud_at(t) - peak                                    # 0 = as loud as the recording gets
        if marked:
            hit = v >= ff - 0.5 and rel > -6                       # (and played loud: not an accent in an mf part)
            big = len(ch) >= 3 or t - last > 0.6                   # a full chord, or after a gap
        else:   # it stands out: among the loudest, and well above the last few seconds
            hit = rel > -4 and loud_at(t) >= top and loud_at(t) - context(t) > 6
            big = True
        if hit and big and t - last >= 0.25:
            s = 0.75 + 0.25 * min(1, max(0, (v - ff) / 20)) if marked else 0.8
            out.append([round(t, 3), round(min(1.0, s + max(-0.2, min(0.0, rel / 40))), 2)])
            last = t
    return out
