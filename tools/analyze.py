#!/usr/bin/env python3
"""What a Sound Lab measurement says. numpy; pictures only when matplotlib is there.

  analyze.py soundlab-<date>.zip [-o OUT]                the phone's zip (or its unpacked folder)
  analyze.py RECORDING --session session.jsonl [-o OUT]  one long recording made without Bluetooth, with the car's record of the same run

Writes OUT/report.md (read this first), OUT/curves.csv (every curve, 1/6 octave), OUT/data.json (everything) and OUT/*.png.
Levels are dB; only differences and shapes mean something: a phone is no calibrated microphone. docs/ANALYSIS.md says how to read it."""
import argparse
import csv
import io
import json
import re
import struct
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import make_signals as S  # noqa: E402
import sl_plan as P  # noqa: E402

FS = P.RATE
CENTERS = 1000 * 2.0 ** (np.arange(-33, 26) / 6)                 # 22 Hz .. 18 kHz, 1/6 octave
BANDS = {"sub 25-50": (25, 50), "bass 50-120": (50, 120), "upper bass 120-250": (120, 250), "low mid 250-500": (250, 500), "mid 500-2k": (500, 2000),
         "presence 2-5k": (2000, 5000), "treble 5-12k": (5000, 12000)}
REF = "mid 500-2k"


# ---------------------------------------------------------------- files
def wav(b):
    """A 48 kHz float or 16-bit WAV -> mono samples."""
    i, fmt = 12, None
    while i + 8 <= len(b):
        k, n = b[i:i + 4], struct.unpack("<I", b[i + 4:i + 8])[0]
        if k == b"fmt ":
            fmt = struct.unpack("<HHIIHH", b[i + 8:i + 24])
        if k == b"data":
            d = b[i + 8:i + 8 + n] if n else b[i + 8:]
            f, ch, rate = fmt[0], fmt[1], fmt[2]
            if rate != FS:
                raise SystemExit(f"{rate} Hz: only 48000 is read here")
            d = d[:len(d) // (4 if f == 3 else 2) * (4 if f == 3 else 2)]
            x = np.frombuffer(d, "<f4").astype(float) if f == 3 else np.frombuffer(d, "<i2") / 32768
            return x[:len(x) // ch * ch].reshape(-1, ch).mean(axis=1)
        i += 8 + n + (n & 1)
    raise SystemExit("not a WAV file")


def load(path):
    """-> {name: bytes}"""
    p = Path(path)
    if p.is_dir():
        return {f.name: f.read_bytes() for f in p.iterdir() if f.is_file()}
    with zipfile.ZipFile(p) as z:
        return {Path(n).name: z.read(n) for n in z.namelist() if not n.endswith("/")}


def jsonl(b):
    return [json.loads(x) for x in b.decode("utf-8", "replace").splitlines() if x.strip()]


# ---------------------------------------------------------------- where the take is in the recording
def envelope(x, ref):
    """Matched filter for ref, its envelope."""
    n = 1 << int(np.ceil(np.log2(len(x) + len(ref))))
    Y = np.fft.fft(x, n) * np.conj(np.fft.fft(ref, n))
    Y[n // 2 + 1:] = 0
    Y[1:n // 2] *= 2
    return np.abs(np.fft.ifft(Y))[:len(x)]


def align(x, kind, near=None):
    """-> (place of the take's sample 0 in x, the phone's clock against the car's, how sure: peak over the ordinary). The four chirps are looked for
    together; near: (from, to) in samples."""
    lay, _n = P.layout(kind)
    at = [l[3] for l in lay if l[0] == "sync"]
    e = envelope(x, S.signal("sync"))
    med = np.median(e) + 1e-12
    w = 240                                         # +- 5 ms for reflections, the clocks, and the speaker that plays them
    k = len(e) // 48 * 48
    m = e[:k].reshape(-1, 48).max(axis=1)           # 1 ms steps for the search
    rng = np.arange(len(m))
    score = np.zeros(len(m))
    for a in at:
        j = np.round(rng + (a - at[0]) / 48).astype(int)
        ok = j < len(m)
        v = np.zeros(len(m))
        v[ok] = m[j[ok]]
        score += np.log(np.maximum(v, med))
    if near:
        lo, hi = [int(max(0, (q + at[0]) / 48)) for q in near]
        score[:lo] = score[hi:] = -1e9
    c = int(np.argmax(score)) * 48

    def fine(a):
        lo = max(0, c + a - at[0] - w)
        return lo + int(np.argmax(e[lo:lo + 2 * w + 48]))
    got = [fine(a) for a in at]
    sure = float(min(e[g] for g in got) / med)
    rate = (got[-1] + got[-2] - got[0] - got[1]) / float(at[-1] + at[-2] - at[0] - at[1])
    if abs(rate - 1) > 5e-4:
        rate = 1.0
    return got[0] - at[0] * rate, rate, sure


# ---------------------------------------------------------------- curves
_spec = {}


def ir(x, start, what, tail=0.6, pre=1.0):
    """The impulse response of a sweep that begins at start: pre seconds before time 0 (the harmonics are there), tail after."""
    n = P.LENGTH[what]
    N = 1 << int(np.ceil(np.log2(n + int((tail + pre + 0.2) * FS))))
    if (what, N) not in _spec:
        ref = np.fft.rfft(S.signal(what), N)
        p = np.abs(ref) ** 2
        f = np.fft.rfftfreq(N, 1 / FS)
        lo, hi = (17, 230) if what == "lfe" else (P.F0 * 1.05, P.F1 * 0.97)
        inside = (f > lo) & (f < hi)
        reg = np.where(inside, 1e-4 * np.median(p[inside]), 1e3 * p.max())
        _spec[what, N] = np.conj(ref) / (p + reg)
    s = int(round(start))
    seg = np.zeros(N)
    a, b = max(0, s), min(len(x), s + n + int(tail * FS))
    if b > a:
        seg[a - s:b - s] = x[a:b]
    h = np.fft.irfft(np.fft.rfft(seg) * _spec[what, N], N)
    return np.concatenate([h[-int(pre * FS):], h[:int(tail * FS)]]), int(pre * FS)


def smooth(f, power, centers=CENTERS, frac=6):
    """Mean power in 1/frac octave around each center, dB."""
    c = np.concatenate([[0], np.cumsum(power)])
    i = np.searchsorted(f, centers * 2 ** (-0.5 / frac))
    j = np.maximum(np.searchsorted(f, centers * 2 ** (0.5 / frac)), i + 1)
    return 10 * np.log10((c[np.minimum(j, len(power))] - c[i]) / (j - i) + 1e-20)


def curve(h, zero, ms=300):
    """Magnitude of what comes from 3 ms before the first sound to ms after it."""
    p = zero - int(0.01 * FS) + int(np.argmax(np.abs(h[zero - int(0.01 * FS):zero + int(0.06 * FS)])))
    a = max(0, p - int(0.003 * FS))
    g = h[a:p + int(ms / 1000 * FS)].copy()
    k = len(g) // 5
    g[-k:] *= np.cos(np.linspace(0, np.pi / 2, k)) ** 2
    N = 1 << 16
    return smooth(np.fft.rfftfreq(N, 1 / FS), np.abs(np.fft.rfft(g, N)) ** 2), p


def band(c, lo, hi, centers=CENTERS):
    """Mean power of a curve over a band, dB."""
    m = (centers >= lo) & (centers <= hi)
    return float(10 * np.log10(np.mean(10 ** (c[m] / 10))))


def decay(h, peak, fc):
    """ms until the energy still to come is 20 dB down, one octave around fc (Schroeder), and the part (dB) that comes later than 50 ms."""
    N = 1 << 16
    H = np.fft.rfft(h[max(0, peak - 240):peak + int(0.45 * FS)], N)
    f = np.fft.rfftfreq(N, 1 / FS)
    H *= np.exp(-0.5 * (np.log2(np.maximum(f, 1) / fc) / 0.35) ** 2)
    e = np.fft.irfft(H, N)[:int(0.45 * FS)] ** 2
    left = np.cumsum(e[::-1])[::-1]
    d = 10 * np.log10(left / left[0] + 1e-12)
    return float(np.argmax(d < -20) / FS * 1000), float(d[240 + int(0.05 * FS)])


def harmonics(h, zero, what):
    """2nd and 3rd harmonic of the sweep against the linear part, dB, for tones from 60 to 400 Hz and from 400 Hz to 3 kHz."""
    n = P.LENGTH[what]
    k = np.log(P.F1 / P.F0)
    N = 1 << 15
    f = np.fft.rfftfreq(N, 1 / FS)

    def part(o):
        at = zero - int(n * np.log(o) / k)
        w = int(0.03 * FS)
        a = max(0, at - w // 3)
        return smooth(f, np.abs(np.fft.rfft(h[a:at + w] * np.hanning(at + w - a), N)) ** 2, CENTERS * o)
    lin = part(1)
    out = {}
    for name, lo, hi in (("60-400", 60, 400), ("400-3k", 400, 3000)):
        out[name] = {f"h{o}": round(band(part(o), lo, hi) - band(lin, lo, hi), 1) for o in (2, 3)}
    return out


def psd(x):
    N = 1 << 14
    w = np.hanning(N)
    p = np.zeros(N // 2 + 1)
    k = 0
    for i in range(0, len(x) - N + 1, N // 2):
        p += np.abs(np.fft.rfft(x[i:i + N] * w)) ** 2
        k += 1
    return np.fft.rfftfreq(N, 1 / FS), p / max(1, k) / (w ** 2).sum()


# ---------------------------------------------------------------- one take
def measure(x, kind, near=None, mic=None):
    zero, rate, sure = align(x, kind, near)
    lay, _n = P.layout(kind)
    r = {"start_s": round(zero / FS, 3), "clock_ppm": round((rate - 1) * 1e6, 1), "sure": round(sure, 1), "curves": {}, "arrival_ms": {}, "parts": {}}
    a = int(max(0, zero))
    quiet = x[a:a + int(0.8 * FS)]                      # the second before the first chirp
    f, p = psd(quiet) if len(quiet) > 1 << 14 else psd(np.zeros(1 << 15))
    r["noise_psd"] = smooth(f, p)
    seen = {}
    for what, route, db, at, n in lay:
        if what == "sync":
            continue
        s = zero + at * rate
        if what == "pink":
            seg = x[int(s) + 9600:int(s + n * rate) - 9600]
            f, p = psd(seg)
            f2, q = psd(S.signal("pink")[9600:-9600, 0] * 10 ** (db / 20))
            c = smooth(f, p) - smooth(f2, q) - 3.0      # two noises play, and do not add up like one
            key = "wave"
            r["snr"] = {"wave": (smooth(f, p) - r["noise_psd"])}
        else:
            h, z = ir(x, s, what)
            c, peak = curve(h, z)
            c = c - db
            key = route if route not in seen else f"{route}{seen[route]}"
            seen[route] = seen.get(route, 0) + 1
            if kind == "levels":
                key = f"{route}{db:.0f}"
            r["arrival_ms"][key] = round((peak - z) / FS * 1000, 2)
            r["parts"][key] = {"decay20_ms": {str(q): round(decay(h, peak, q)[0]) for q in (63, 125, 250, 500, 1000, 2000)},
                               "after50ms_db": {str(q): round(decay(h, peak, q)[1], 1) for q in (125, 250, 500, 1000)}}
            if what == "long":
                r["parts"][key]["harmonics"] = harmonics(h, z, what)
            # noise as the sweep sees it: its energy is spread over the sweep, 1/f like
            r.setdefault("snr", {})[key] = snr_sweep(x, s, what, r["noise_psd"])
        r["curves"][key] = c - mic if mic is not None else c
    cs = r["curves"]
    if "L" in cs and "R" in cs:
        cs["both"] = 10 * np.log10((10 ** (cs["L"] / 10) + 10 ** (cs["R"] / 10)) / 2)      # power, as music's two channels mostly add
    return r


def snr_sweep(x, s, what, noise):
    """Level of the recorded sweep while it passes each frequency, against the noise in the same 1/6 octave."""
    n = P.LENGTH[what]
    lo, hi = (15.0, 250.0) if what == "lfe" else (P.F0, P.F1)
    out = []
    for i, fc in enumerate(CENTERS):
        t = n * np.log(max(fc, lo) / lo) / np.log(hi / lo)
        w = n * np.log(2) / 6 / np.log(hi / lo) / 2
        a, b = int(max(0, s + t - w)), int(s + t + w)
        if fc > hi or b > len(x) or b - a < 32:
            out.append(np.nan)
            continue
        out.append(10 * np.log10(np.mean(x[a:b] ** 2) + 1e-20) - (noise[i] + 10 * np.log10(2 * fc * (2 ** (1 / 12) - 2 ** (-1 / 12)) / FS)))
    return np.array(out)


# ---------------------------------------------------------------- everything together
def mic_curve(take):
    """What the phone says about its own microphone, as a correction; None when it does not say."""
    for m in take.get("microphones") or []:
        r = [(f, g) for f, g in m.get("response") or [] if f > 0]
        if len(r) > 5:
            r.sort()
            g = np.interp(np.log(CENTERS), np.log([a for a, _ in r]), [b for _, b in r])
            return g - np.interp(np.log(1000), np.log(CENTERS), g)
    return None


def gather(files):
    """The phone's zip -> [(take record, samples)]"""
    out = []
    for t in jsonl(files["takes.jsonl"]):
        if t.get("file") in files:
            out.append((t, wav(files[t["file"]])))
    return out


def shape(c):
    """A curve against its own middle."""
    return c - band(c, *BANDS[REF])


def analyze(takes, mic_on=True):
    res = {}
    for t, x in takes:
        kind = "track" if t["id"] == "track" else P.BY_ID[t["id"]].kind
        g = mic_curve(t) if mic_on else None
        r = measure(x, kind, t.get("near"), g)
        c = t.get("car") or {}
        key = t["id"] if t["id"] != "track" else "track " + t.get("player", "")
        while key in res:                                   # taken again: the newest counts, the one before stays
            key += "'"
        r.update(id=t["id"], kind=kind, peak_db=t.get("peak_db"), clipped=t.get("clipped"), spoilt=t.get("spoilt"), volume=c.get("volume"), raw=c.get("raw"),
                 values=c.get("values"), exact=c.get("exact"), mic_corrected=g is not None)
        res[key] = r
    return res


def main_curve(r):
    for k in ("both", "wave", "M"):
        if k in r["curves"]:
            return r["curves"][k]
    return None


def row(name, c):
    s = shape(c)
    return "| " + " | ".join([name] + [f"{band(s, *b):+.1f}" for b in BANDS.values()]) + " |"


HEAD = "| | " + " | ".join(BANDS) + " |\n|" + "---|" * (len(BANDS) + 1)


def diff_row(name, a, b):
    d = a - b
    v = []
    for lo, hi in BANDS.values():
        m = (CENTERS >= lo) & (CENTERS <= hi)
        v.append(f"{np.mean(d[m]):+.1f}")
    return "| " + " | ".join([name] + v) + " |"


def pct(v):
    return 100 * 10 ** (v / 20)


def report(res, notes):
    o = ["# Sound Lab measurement", ""]
    o += notes
    bad = []
    for k, r in res.items():
        w = []
        if r["sure"] < 8:
            w.append(f"chirps hardly found ({r['sure']})")
        if r["clipped"]:
            w.append(f"{r['clipped']} clipped samples")
        if r["spoilt"]:
            w.append("spoilt (the car spoke, or too short)")
        if r["exact"] is False:
            w.append("the car did not take every setting")
        s = r.get("snr", {}).get("both" if "both" in r.get("snr", {}) else "L" if "L" in r.get("snr", {}) else "wave")
        if s is not None:
            low = [f"{f:.0f}" for f, q in zip(CENTERS, s) if 40 < f < 12000 and q < 10]
            if low:
                w.append("under 10 dB above the noise at " + ", ".join(low[:8]) + (" ..." if len(low) > 8 else "") + " Hz")
        if w:
            bad.append(f"- **{k}**: " + "; ".join(w))
    vols = {r["volume"] for r in res.values() if r["volume"] is not None}
    if len(vols) > 1:
        bad.append(f"- the volume was not the same in all takes: {sorted(vols)}")
    o += ["## Can it be trusted?", ""] + (bad or ["- nothing speaks against it"])
    if "asis" in res and "again" in res:
        d = res["asis"]["curves"]["both"] - res["again"]["curves"]["both"]
        m = (CENTERS > 60) & (CENTERS < 10000)
        o.append(f"- the same settings at the start and at the end differ by {np.sqrt(np.mean((d[m] - d[m].mean()) ** 2)):.1f} dB (RMS, 60 Hz to 10 kHz): smaller differences below mean nothing")
    o.append("- microphone curve: " + ("the phone's own, taken out" if all(r["mic_corrected"] for r in res.values()) else "not known: treat the ends (under 60 Hz, over 8 kHz) of absolute shapes with care; "
             "differences between takes are not touched by it"))
    o += ["", "## Settings of the car in each take", "", "| take | bass | mid | treble | balance | fader | speed vol. | surround | VIP | volume |", "|" + "---|" * 10]
    for k, r in res.items():
        if r["values"]:
            o.append("| " + " | ".join([k] + [P.shown(n, r["values"][n]) for n in P.ORDER] + [str(r["volume"])]) + " |")
    o += ["", f"## Tonal balance: each band against {REF} Hz, dB", "", HEAD]
    o += [row(k, main_curve(r)) for k, r in res.items() if main_curve(r) is not None]
    o += ["", "Around a car seat a gentle fall is normal: bass some dB above the middle, treble some dB below. \"Muddy\" = 120-500 Hz high against 2-5 kHz, or slow decay there.", ""]
    ref = {"rest": res.get("flat"), "head": res.get("wave_flat")}
    if ref["rest"]:
        o += ["## What each setting really does: minus \"flat\", dB", "", HEAD]
        for k, r in res.items():
            f = ref["head"] if r["kind"] == "wave" else ref["rest"]
            if f and r is not f and r["kind"] in ("pair", "full", "wave"):
                o.append(diff_row(k + (" (louder/quieter as a whole included)" if r["volume"] != f["volume"] else ""), main_curve(r), main_curve(f)))
        o.append("")
    if "asis" in res and "surround" in res:
        o += ["## Surround Sound switched over, everything else as it is: minus \"asis\", dB", "", HEAD, diff_row("surround", main_curve(res["surround"]), main_curve(res["asis"]))]
        for k in ("M", "S"):
            o.append(diff_row({"M": "the same in both channels (voices)", "S": "opposite in both (width)"}[k], res["surround"]["curves"][k], res["asis"]["curves"][k]))
        o.append("")
    o += ["## Time", "", "| take, channel | first sound, ms | 63 | 125 | 250 | 500 | 1k | 2k Hz: ms to -20 dB | later than 50 ms at 125 / 250 / 500 / 1k, dB |", "|" + "---|" * 9]
    for k, r in res.items():
        if r["kind"] in ("full", "track", "disc"):
            for c, p in r["parts"].items():
                d, e = p["decay20_ms"], p["after50ms_db"]
                o.append(f"| {k} {c} | {r['arrival_ms'][c]:.1f} | " + " | ".join(str(d[q]) for q in d) + " | " + " / ".join(f"{v:.0f}" for v in e.values()) + " |")
    for k, r in res.items():
        if {"L", "R", "M"} <= set(r["curves"]):
            c = r["curves"]
            s = c["M"] - 10 * np.log10(10 ** (c["L"] / 10) + 10 ** (c["R"] / 10))
            o += ["", f"{k}: both channels together against their powers added (+3 = in step, under -3 = they cancel): "
                  + ", ".join(f"{n} {np.mean(s[(CENTERS >= a) & (CENTERS <= b)]):+.1f}" for n, (a, b) in BANDS.items())]
            i = int(np.argmin(np.where((CENTERS > 60) & (CENTERS < 1000), s, 9)))
            o.append(f"{k}: deepest hole of both together under 1 kHz: {s[i]:+.1f} dB at {CENTERS[i]:.0f} Hz. Left minus right level: {np.mean((c['L'] - c['R'])[(CENTERS > 200) & (CENTERS < 8000)]):+.1f} dB")
    o += ["", "## Distortion (harmonics of the long sweeps)", ""]
    for k, r in res.items():
        for c, p in r["parts"].items():
            if "harmonics" in p:
                o.append(f"- {k} {c}: " + "; ".join(f"{b} Hz: 2nd {pct(v['h2']):.1f} %, 3rd {pct(v['h3']):.1f} %" for b, v in p["harmonics"].items()))
    if "levels" in res:
        c = res["levels"]["curves"]
        o += ["", "## Loudness: does the sound change with the level of the music? minus the middle level, dB", "", HEAD, diff_row("12 dB quieter", c["M-36"], c["M-24"]), diff_row("12 dB louder", c["M-12"], c["M-24"])]
    if "speakers" in res:
        o += ["", "## The six channels alone (AC-3), against the center's middle, dB", "", HEAD]
        z = band(res["speakers"]["curves"]["c2"], *BANDS[REF])
        for i, n in enumerate(("front left", "front right", "center", "LFE", "surround left", "surround right")):
            c = res["speakers"]["curves"][f"c{i}"]
            o.append("| " + " | ".join([n] + [f"{band(c - z, *b):+.1f}" if i != 3 or b[1] <= 120 else "" for b in BANDS.values()]) + " |")
    for k, r in res.items():
        if r["id"] == "track" and "asis" in res:
            a, b = shape(r["curves"]["both"]), shape(res["asis"]["curves"]["both"])
            o += ["", f"## {k}: the other player against the car's own (\"asis\"), each against its own middle, dB", "", HEAD, diff_row(k, a, b)]
    return "\n".join(o) + "\n"


def pictures(res, out):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return
    for name, ids in (("balance", ("asis", "surround", "tones", "flat")), ("tones", ("bass_up", "mid_up", "treble_up", "flat", "flat_surround")), ("head", ("wave_asis", "wave_surround", "wave_flat"))):
        ids = [i for i in ids if i in res]
        if not ids:
            continue
        fig, ax = plt.subplots(figsize=(11, 5))
        for i in ids:
            ax.semilogx(CENTERS, shape(main_curve(res[i])), label=i)
        ax.set(xlabel="Hz", ylabel=f"dB against {REF}", ylim=(-30, 25), xlim=(25, 18000))
        ax.grid(True, which="both", alpha=0.3)
        ax.legend()
        fig.tight_layout()
        fig.savefig(out / f"{name}.png", dpi=110)
        plt.close(fig)


def plain(v):
    if isinstance(v, np.ndarray):
        return [None if np.isnan(q) else round(float(q), 2) for q in v]
    if isinstance(v, dict):
        return {k: plain(q) for k, q in v.items()}
    return v


def solo(recording, session):
    """One long recording + the car's session.jsonl -> [(take, samples)]"""
    with tempfile.TemporaryDirectory() as d:
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(recording), "-ac", "1", "-ar", "48000", "-c:a", "pcm_f32le", d + "/x.wav"], check=True)
        x = wav(Path(d, "x.wav").read_bytes())
    ts = [e for e in jsonl(Path(session).read_bytes()) if e["e"] == "take"]
    if not ts:
        raise SystemExit("no take in the car's record")
    # the first take that can be found gives the offset between the two clocks; the others are where the car says, give or take a second
    best = max(ts, key=lambda t: t["secs"])
    zero, _r, _s = align(x, best["kind"])
    off, out = zero - best["begun"] * FS, []
    for t in ts:
        a = int(t["begun"] * FS + off)
        lo, hi = max(0, a - 2 * FS), a + int((t["secs"] + 3) * FS)
        if a < -FS or lo >= len(x):
            continue
        out.append(({"id": t["id"], "car": t, "near": (0, 4 * FS), "spoilt": t.get("disturbed")}, x[lo:hi]))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input")
    ap.add_argument("--session")
    ap.add_argument("-o", "--out")
    ap.add_argument("--no-mic-curve", action="store_true", help="do not take the phone's own microphone curve out")
    a = ap.parse_args()
    notes = []
    if a.session:
        takes = solo(a.input, a.session)
    else:
        files = load(a.input)
        takes = gather(files)
        car = [n for n in files if re.fullmatch(r"\d+_car\.txt", n)]
        notes = [f"The car's own description of its sound: {', '.join(sorted(car)) or 'missing'} in the zip. What was said between phone and car: talk.jsonl.", ""]
    if not takes:
        raise SystemExit("no recordings")
    res = analyze(takes, not a.no_mic_curve)
    out = Path(a.out or Path(a.input).with_suffix("").name + "-report")
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.md").write_text(report(res, notes))
    (out / "data.json").write_text(json.dumps({"centers": plain(CENTERS), "takes": plain(res)}, indent=1))
    b = io.StringIO()
    w = csv.writer(b)
    cols = [(k, c) for k, r in res.items() for c in r["curves"]]
    w.writerow(["Hz"] + [f"{k}:{c}" for k, c in cols])
    for i, f in enumerate(CENTERS):
        w.writerow([f"{f:.1f}"] + [f"{res[k]['curves'][c][i]:.2f}" for k, c in cols])
    (out / "curves.csv").write_text(b.getvalue())
    pictures(res, out)
    print(out / "report.md")


if __name__ == "__main__":
    main()
