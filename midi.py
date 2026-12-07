"""Reads a MIDI file (for example one downloaded from MuseScore) into notes, bar lines and key.

No extra packages: MIDI is a simple format. Times come out in seconds of the score's own tempo;
server.py then spreads them over the recording."""
import struct


def _varlen(data, i):
    v = 0
    while True:
        b = data[i]; i += 1
        v = (v << 7) | (b & 0x7F)
        if not b & 0x80:
            return v, i


def read(data):
    """Returns {notes: [[start s, length s, MIDI note, velocity 1-127, track]], bars: [s], key: sharps}."""
    if data[:4] != b"MThd":
        raise ValueError("not a MIDI file")
    _, _, ntracks, division = struct.unpack(">IHHH", data[4:14])
    if division & 0x8000:
        raise ValueError("SMPTE timing isn't supported")
    pos, tracks = 8 + struct.unpack(">I", data[4:8])[0], []
    for _ in range(ntracks):
        if data[pos:pos + 4] != b"MTrk":
            break
        size = struct.unpack(">I", data[pos + 4:pos + 8])[0]
        tracks.append(data[pos + 8:pos + 8 + size]); pos += 8 + size

    tempos, sigs, key, key_seen, raw = [(0, 500000)], [(0, 4, 4)], 0, False, []    # (tick, µs per beat), (tick, num, den)
    for tn, t in enumerate(tracks):
        i, tick, status, on = 0, 0, 0, {}
        while i < len(t):
            d, i = _varlen(t, i); tick += d
            b = t[i]
            if b & 0x80:
                status = b; i += 1
            if status == 0xFF:
                kind = t[i]; ln, i = _varlen(t, i + 1); body = t[i:i + ln]; i += ln
                if kind == 0x51 and ln == 3:
                    tempos.append((tick, int.from_bytes(body, "big")))
                elif kind == 0x58 and ln >= 2:
                    sigs.append((tick, body[0], 2 ** body[1]))
                elif kind == 0x59 and ln >= 1 and not key_seen:   # the first key signature
                    key, key_seen = struct.unpack("b", body[:1])[0], True
                elif kind == 0x2F:
                    break
            elif status in (0xF0, 0xF7):
                ln, i = _varlen(t, i); i += ln
            else:
                kind, ch = status & 0xF0, status & 0x0F
                if kind in (0xC0, 0xD0):
                    i += 1; continue
                a, v = t[i], t[i + 1]; i += 2
                if kind == 0x90 and v:
                    on.setdefault((ch, a), []).append((tick, v))
                elif kind == 0x80 or (kind == 0x90 and not v):
                    if on.get((ch, a)):
                        start, vel = on[(ch, a)].pop(0)
                        if ch != 9:                          # (channel 10 is drums)
                            raw.append((start, tick, a, vel, tn))
    if not raw:
        raise ValueError("no notes in this file")

    tempos = sorted(dict(tempos).items())                       # one tempo per tick, in order
    def seconds(tick):
        s, last_t, last_us = 0.0, 0, 500000
        for tt, us in tempos:
            if tt >= tick:
                break
            s += (tt - last_t) * last_us / division / 1e6; last_t, last_us = tt, us
        return s + (tick - last_t) * last_us / division / 1e6

    used = sorted({n[4] for n in raw})
    notes = sorted([[round(seconds(a), 4), round(seconds(b) - seconds(a), 4), p, v, used.index(tr)]
                    for a, b, p, v, tr in raw])
    # bar lines from the time signatures
    end, bars, sigs = max(n[1] for n in raw), [], sorted(dict((s[0], s) for s in sigs).values())
    pickups = []
    for k, (tick, num, den) in enumerate(sigs):
        stop = sigs[k + 1][0] if k + 1 < len(sigs) else end
        step = division * 4 * num // den
        if step > 0:
            bars += [round(seconds(t), 4) for t in range(tick, stop, step)]
            if k == 0:
                pickups = [(t, stop) for t in _pickups(step, division)]
    # Music can begin with a pickup before the first full bar (Für Elise's E-D#), with a short bar
    # to make up for it at the repeat. The MIDI file doesn't say: each possible pickup's bars are
    # kept, and the printed page shows which is right (sheetpdf.pick_bars).
    alt = []
    for off, stop in pickups:
        t = _bar_ticks(raw, sigs[0][0], stop, division * 4 * sigs[0][1] // sigs[0][2], division, off)
        rest = [b for b in bars if b >= seconds(stop) - 1e-6]
        alt.append([round(seconds(x), 4) for x in t] + rest)
    onsets = sorted({round(seconds(a), 3) for a, *_ in raw})
    return {"notes": notes, "bars": bars, "alt": alt, "onsets": onsets, "key": key, "tracks": len(used)}



def _pickups(step, division):
    """The pickups a bar of `step` ticks could have: every sixteenth note short of a bar."""
    unit = division // 4
    return list(range(unit, step, unit)) if unit > 0 and step % unit == 0 else []


def _bar_ticks(raw, start, stop, step, division, pickup):
    """Where the bars start (ticks), after a pickup of `pickup` ticks: every `step` from there, but
    with a short bar wherever the music fits much better with one (the end of a repeat, which makes
    up for the pickup). Bars usually start with more notes, and lower ones, than the beats between."""
    unit = division // 4
    weight = {}
    for a, _, p, _, _ in raw:
        if start <= a < stop:
            weight[a] = weight.get(a, 0) + 1 + (p < 60)
    n, full, first = (stop - start) // unit + 1, step // unit, pickup // unit
    w = [weight.get(start + i * unit, 0) for i in range(n)]
    mean = sum(w) / max(1, sum(1 for x in w if x)) or 1
    short = 3.0 * mean                                  # what a short bar costs
    NEG = float("-inf")
    best, back = [NEG] * n, [0] * n
    if first < n:
        best[first], back[first] = w[first], 0
    for i in range(first, n):                           # best[i]: a bar line at i, the best way there
        if best[i] == NEG:
            continue
        for j in range(1, full + 1):
            k = i + j
            if k >= n:
                break
            v = best[i] + w[k] - (0 if j == full else short)
            if v > best[k]:
                best[k], back[k] = v, i
    last = max(range(max(first, n - full), n), key=lambda i: best[i])
    out = [last]
    while out[-1] > first:
        out.append(back[out[-1]])
    return [start] + [start + i * unit for i in reversed(out)]
