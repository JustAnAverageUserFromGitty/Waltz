"""Falling notes: works out which notes are played in a song, so the player can show them.

Uses the note-recognition model from Spotify's Basic Pitch (models/nmp.onnx, Apache-2.0, see
models/LICENSE-basic-pitch.txt), run with onnxruntime when the PC has it, or else with plain
numpy (onnx_np.py, same results, slower). The steps around the model are a
simplified copy of Basic Pitch's own (inference.py and note_creation.py)."""
from pathlib import Path

import numpy as np

SR, HOP = 22050, 256                 # the model's sample rate and frame step
FPS = SR // HOP                      # 86 frames a second
WINDOW = SR * 2 - HOP                # the model looks at ~2 s at a time
OVERLAP = 30                         # frames shared by neighbouring windows
MODEL = Path(__file__).parent / "models" / "nmp.onnx"
_session = None


def _model():
    """A function: windows (n, samples, 1) -> (note, onset) arrays (n, frames, 88)."""
    global _session
    if _session is None:
        try:
            import onnxruntime as ort
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 2      # leave the PC's other cores free for streaming
            s = ort.InferenceSession(str(MODEL), opts, providers=["CPUExecutionProvider"])
            _session = lambda w: s.run(["StatefulPartitionedCall:1", "StatefulPartitionedCall:2"], {"serving_default_input_2:0": w})
            _session.engine = "onnxruntime"
        except Exception:
            import onnx_np
            m = onnx_np.Model()
            _session = lambda w: (lambda r: (r["note"], r["onset"]))(m.run(w))
            _session.engine = "numpy"
    return _session


def engine():
    return _model().engine


def activations(x, on_part=None):
    """x: mono float32 at SR. Returns (note, onset) matrices: frames x 88 piano keys, 0..1.
    on_part(note, onset), if given, is called with the matrices so far now and then on the way."""
    olap = OVERLAP * HOP
    hop = WINDOW - olap
    x = np.concatenate([np.zeros(olap // 2, "float32"), x.astype("float32")])
    notes, onsets = [], []
    run = _model()
    windows = []
    for i in range(0, len(x), hop):
        w = x[i:i + WINDOW]
        windows.append(np.pad(w, (0, WINDOW - len(w))) if len(w) < WINDOW else w)
    n = OVERLAP // 2
    total = int(np.floor((len(x) - olap // 2) * FPS / SR))
    unwrap = lambda parts: np.concatenate([p[n:-n] for p in parts])[:total]
    for k, a in enumerate(range(0, len(windows), 8)):   # a few windows (~13 s) at a time
        note, onset = run(np.stack(windows[a:a + 8])[:, :, None])
        notes.extend(note); onsets.extend(onset)
        if on_part and a + 8 < len(windows) and k in (0, 1) or on_part and k % 4 == 3:
            on_part(unwrap(notes), unwrap(onsets))      # the start first, so it can be shown sooner
    return unwrap(notes), unwrap(onsets)


def frame_times(n):
    """Basic Pitch's own frame-to-seconds conversion (each window drifts a little)."""
    per_window = FPS * 2
    offset = (HOP / SR) * (per_window - WINDOW / HOP) + 0.0018
    return np.arange(n) * HOP / SR - offset * np.floor(np.arange(n) / per_window)


def find_notes(frames, onsets, onset_thresh=0.5, frame_thresh=0.3, min_len=11, energy_tol=11):
    """Turn the matrices into notes: (start frame, end frame, key 0..87, loudness 0..1)."""
    n = frames.shape[0]
    if n < 3:
        return []
    # extra onsets where a note suddenly gets louder
    d = [np.vstack([np.zeros((k, 88)), frames])[k:] - np.vstack([np.zeros((k, 88)), frames])[:-k] for k in (1, 2)]
    diff = np.clip(np.min(d, axis=0), 0, None); diff[:2] = 0
    if diff.max() > 0:
        onsets = np.maximum(onsets, onsets.max() * diff / diff.max())
    peak = np.zeros_like(onsets)
    mid = (onsets[1:-1] > onsets[:-2]) & (onsets[1:-1] > onsets[2:])
    peak[1:-1][mid] = onsets[1:-1][mid]
    ts, ks = np.where(peak >= onset_thresh)
    left = frames.copy()
    out = []
    for t, k in zip(ts[::-1], ks[::-1]):          # backwards in time, like Basic Pitch
        if t >= n - 1:
            continue
        i, quiet = t + 1, 0
        while i < n - 1 and quiet < energy_tol:
            quiet = quiet + 1 if left[i, k] < frame_thresh else 0
            i += 1
        i -= quiet
        if i - t <= min_len:
            continue
        left[t:i, max(0, k - 1):k + 2] = 0
        out.append((int(t), int(i), int(k), float(frames[t:i, k].mean())))
    return out


def transcribe(samples, on_part=None):
    """samples: mono float32 at SR. Returns notes as [start s, length s, MIDI note, loudness 0-99].
    on_part(notes, seconds), if given, gets the notes found so far while it works: everything that
    starts before `seconds` (the last moments are left for the next part, as a note there may go on)."""
    def part(f, o):
        done = len(f) / FPS - 1.5
        on_part([nt for nt in _to_notes(f, o) if nt[0] < done], round(done, 2))
    return _to_notes(*activations(samples, part if on_part else None))


def _to_notes(frames, onsets):
    times = frame_times(len(frames) + 1)
    notes = [[round(float(times[a]), 3), round(float(times[b] - times[a]), 3), k + 21, int(min(1, amp * 1.6) * 99)]
             for a, b, k, amp in find_notes(frames, onsets)]
    # drop faint overtones: a quiet note starting with a loud one an octave/fifth/etc. below it
    loud = [(st, k) for st, _, k, v in notes if v >= 90]
    over = {12, 19, 24, 28, 31, 36}
    notes = [n for n in notes if n[3] >= 70 or not any(abs(n[0] - st) < 0.04 and n[2] - k in over for st, k in loud)]
    notes.sort()
    return notes
