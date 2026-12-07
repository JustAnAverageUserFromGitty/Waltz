"""A small runner for the note-recognition model in plain numpy.

The PC normally runs the model with onnxruntime. Where that can't be installed (for example a
Python version it doesn't support yet), this runs the same model, a little slower, with numpy
alone. It knows only the handful of steps this one model uses. The model was exported once into
models/nmp_graph.json (the steps) and models/nmp_weights.npz (the numbers)."""
import json
from pathlib import Path

import numpy as np

HERE = Path(__file__).parent / "models"
TYPES = {1: np.float32, 6: np.int32, 7: np.int64, 9: np.bool_, 11: np.float64}


def _conv(x, w, b, a):
    """2-D convolution, NCHW, as one matrix multiply per slice of the output (a few MB at a time)."""
    sh, sw = a.get("strides", [1, 1])
    pt, pl, pb, pr = a.get("pads", [0, 0, 0, 0])
    if a.get("group", 1) != 1 or a.get("dilations", [1, 1]) != [1, 1]:
        raise NotImplementedError("conv options")
    x = np.pad(x, ((0, 0), (0, 0), (pt, pb), (pl, pr)))
    m, c, kh, kw = w.shape
    n, _, h, wd = x.shape
    ho, wo = (h - kh) // sh + 1, (wd - kw) // sw + 1
    if c == 1 and kh == 1 and sh == 1 and sw <= 4 and kw >= 64:
        # a long 1-D filter over the sound itself: quicker as a product of spectra
        size = 1 << int(np.ceil(np.log2(wd + kw)))
        fx = np.fft.rfft(x[:, 0], size)                              # (n, h, f)
        fw = np.conj(np.fft.rfft(w[:, 0, 0], size))                  # (m, f)
        full = np.fft.irfft(fx[:, None] * fw[None, :, None], size)   # (n, m, h, size)
        out = full[..., :(wo - 1) * sw + 1:sw].astype(np.float32)
        return out + b.reshape(1, -1, 1, 1) if b is not None else out
    win = np.lib.stride_tricks.sliding_window_view(x, (kh, kw), axis=(2, 3))[:, :, ::sh, ::sw][:, :, :ho, :wo]
    wm = w.reshape(m, -1).T                              # (c*kh*kw, m)
    out = np.empty((n, ho, wo, m), np.float32)
    step = max(1, (8 << 20) // max(1, n * ho * c * kh * kw * 4))   # output columns per slice
    for j in range(0, wo, step):
        p = win[:, :, :, j:j + step]                     # (n, c, ho, cols, kh, kw)
        p = np.ascontiguousarray(p.transpose(0, 2, 3, 1, 4, 5)).reshape(n, ho, p.shape[3], -1)
        out[:, :, j:j + step] = p @ wm
    out = out.transpose(0, 3, 1, 2)
    if b is not None:
        out = out + b.reshape(1, -1, 1, 1)
    return np.ascontiguousarray(out)


def _slice(x, starts, ends, axes=None, steps=None):
    axes = range(len(starts)) if axes is None else axes
    steps = [1] * len(starts) if steps is None else steps
    idx = [slice(None)] * x.ndim
    for s, e, ax, st in zip(starts, ends, axes, steps):
        idx[int(ax)] = slice(int(s), int(max(min(e, 2 ** 62), -2 ** 62)), int(st))
    return x[tuple(idx)]


def _pad(x, pads, value=None, mode="constant"):
    k = x.ndim
    width = [(int(pads[i]), int(pads[i + k])) for i in range(k)]
    if mode == "reflect":
        return np.pad(x, width, mode="reflect")
    return np.pad(x, width, constant_values=0 if value is None else value)


def _reshape(x, shape):
    shape = [x.shape[i] if s == 0 else int(s) for i, s in enumerate(shape)]
    return x.reshape(shape)


class Model:
    def __init__(self):
        g = json.loads((HERE / "nmp_graph.json").read_text())
        w = np.load(HERE / "nmp_weights.npz")
        self.consts = {k: w[k] for k in w.files}
        self.nodes, self.input, self.outputs = g["nodes"], g["input"], g["outputs"]

    def run(self, x):
        """x: (windows, samples, 1) float32. Returns {'note': ..., 'onset': ...}."""
        v = dict(self.consts)
        v[self.input] = x.astype(np.float32)
        get = lambda name: v[name] if name else None
        for op, ins, outs, a in self.nodes:
            i = [get(n) for n in ins]
            if op == "Conv":
                r = _conv(i[0], i[1], i[2] if len(i) > 2 else None, a)
            elif op == "Reshape":
                r = _reshape(i[0], i[1])
            elif op == "Slice":
                r = _slice(i[0], *[list(t) if t is not None else None for t in i[1:]])
            elif op == "Pad":
                r = _pad(i[0], i[1], i[2] if len(i) > 2 and i[2] is not None and np.size(i[2]) else None, a.get("mode", "constant"))
            elif op == "Unsqueeze":
                r = i[0]
                for ax in sorted(int(t) for t in (i[1] if len(i) > 1 else a["axes"])):
                    r = np.expand_dims(r, ax)
            elif op == "Transpose":
                r = np.transpose(i[0], a["perm"])
            elif op == "Concat":
                r = np.concatenate(i, axis=a["axis"])
            elif op == "Neg":
                r = -i[0]
            elif op in ("Mul", "Add", "Sub", "Div"):
                r = {"Mul": np.multiply, "Add": np.add, "Sub": np.subtract, "Div": np.divide}[op](i[0], i[1])
            elif op == "ReduceSum":
                axes = tuple(int(t) for t in i[1]) if len(i) > 1 and i[1] is not None else None
                r = np.sum(i[0], axis=axes, keepdims=bool(a.get("keepdims", 1)))
            elif op in ("ReduceMin", "ReduceMax"):
                f = np.min if op == "ReduceMin" else np.max
                r = f(i[0], axis=tuple(a["axes"]), keepdims=bool(a.get("keepdims", 1)))
            elif op == "Sqrt":
                r = np.sqrt(i[0])
            elif op == "Log":
                r = np.log(i[0])
            elif op == "Shape":
                r = np.array(i[0].shape, np.int64)
            elif op == "Cast":
                r = i[0].astype(TYPES[a["to"]])
            elif op == "Equal":
                r = np.equal(i[0], i[1])
            elif op == "Where":
                r = np.where(i[0], i[1], i[2])
            elif op == "Relu":
                r = np.maximum(i[0], 0)
            elif op == "Sigmoid":
                r = 1 / (1 + np.exp(-i[0]))
            else:
                raise NotImplementedError(op)
            if isinstance(r, np.ndarray) and r.dtype == np.float64:
                r = r.astype(np.float32)
            v[outs[0]] = r
        return {k: v[name] for k, name in self.outputs.items()}
