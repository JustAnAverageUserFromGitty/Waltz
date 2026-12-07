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
    S, A = _norm(score), _norm(audio)
    cost = 1 - S @ A.T                                            # (score frames, audio frames)
    n, m = cost.shape
    inf = 1e18
    D = np.full((n, m), inf)
    back = np.zeros((n, m), np.int8)
    D[0] = cost[0]                                                 # may start anywhere in the recording
    if n > 1:
        D[1, 1:] = cost[1, 1:] + D[0, :-1]
    for i in range(1, n):
        opts = np.full((3, m), inf)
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
    frame_map, match = warp(score_chroma(notes, end * k), ac)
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
    return {"notes": out, "bars": bars, "key": score["key"], "hands": score["tracks"] >= 2, "match": round(match, 3)}
