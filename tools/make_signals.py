#!/usr/bin/env python3
"""The test sounds as raw 16-bit files for the car:  make_signals.py <out folder> | --track <file.flac>. Always the same bytes for the same numpy.

  sync short long lfe   mono, full scale -0.1 dB; the service sets level and channel
  pink                  stereo, two independent noises, -17 dB RMS, peaks under full scale
  disc.ac3              the whole "disc" take as 5.1 AC-3, 640 kbit/s (ffmpeg): the only way to reach the six channels one by one
tools/analyze.py makes the same sweeps with this file."""
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sl_plan as P  # noqa: E402

PEAK = 10 ** (-0.1 / 20)


def fade(x, n0, n1):
    x[:n0] *= np.sin(np.linspace(0, np.pi / 2, n0)) ** 2
    x[-n1:] *= np.cos(np.linspace(0, np.pi / 2, n1)) ** 2
    return x


def sweep(n, f0, f1, n0=960, n1=240):
    """Exponential sine sweep, amplitude 1."""
    t = np.arange(n) / P.RATE
    T, k = n / P.RATE, np.log(f1 / f0)
    return fade(np.sin(2 * np.pi * f0 * T / k * (np.exp(t * k / T) - 1)), n0, n1)


def signal(what):
    if what == "sync":
        return sweep(P.SYNC, P.C0, P.C1, 720, 720)
    if what == "lfe":
        return sweep(P.SHORT, 15.0, 250.0, 2400, 2400)
    if what == "pink":
        r = np.random.default_rng(20261228)
        X = r.standard_normal((2, P.PINK // 2 + 1)) + 1j * r.standard_normal((2, P.PINK // 2 + 1))
        f = np.fft.rfftfreq(P.PINK, 1 / P.RATE)
        X *= np.where((f >= 20) & (f <= 20000), 1 / np.sqrt(np.maximum(f, 20)), 0)
        x = np.fft.irfft(X, P.PINK)
        x *= 10 ** (-17 / 20) / np.sqrt((x ** 2).mean(axis=1, keepdims=True))
        return np.array([fade(c, 4800, 4800) for c in np.clip(x, -0.98, 0.98)]).T
    return sweep(P.LENGTH[what], P.F0, P.F1)


def pcm(x):
    return np.round(np.clip(x, -1, 1) * PEAK * 32767).astype("<i2").tobytes()


def disc():
    lay, n = P.layout("disc")
    x = np.zeros((n, 6))
    for what, route, db, at, ln in lay:
        x[at:at + ln, int(route[1])] = signal(what) * 10 ** (db / 20)
    return x


def main(out):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    for w in ("sync", "short", "long", "lfe", "pink"):
        (out / f"{w}.pcm").write_bytes(pcm(signal(w)))
    with tempfile.NamedTemporaryFile(suffix=".raw") as t:
        t.write(pcm(disc()))
        t.flush()
        # no level metadata, no filters, no phase shift: the sweeps must come out as they went in
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-bitexact", "-f", "s16le", "-ar", "48000", "-channel_layout", "5.1(side)", "-i", t.name,
                        "-c:a", "ac3", "-b:a", "640k", "-dialnorm", "-31", "-f", "ac3", str(out / "disc.ac3")], check=True)
    print("signals:", ", ".join(f"{p.name} {p.stat().st_size}" for p in sorted(out.iterdir())))


def track(out):
    """The "track" take as a FLAC file: for a player that is not this app (a phone by CarPlay, Bluetooth, USB)."""
    lay, n = P.layout("track")
    x = np.zeros((n, 2))
    for what, route, db, at, ln in lay:
        s = signal(what) * 10 ** (db / 20)
        x[at:at + ln] = s if route == "P" else np.outer(s, {"L": (1, 0), "R": (0, 1), "M": (1, 1), "S": (1, -1)}[route])
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-bitexact", "-f", "s16le", "-ar", "48000", "-ac", "2", "-i", "-", "-metadata", "title=Sound Lab test track", out],
                   input=pcm(x), check=True)


if __name__ == "__main__":
    track(sys.argv[2]) if sys.argv[1] == "--track" else main(sys.argv[1])
