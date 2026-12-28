#!/usr/bin/env python3
"""tools/analyze.py against a car whose faults are known: the takes as the service renders them, through a made-up amplifier (tone controls, Surround),
two speakers in a small room, a phone with another clock and some noise. The report must find what was put in."""
import json
import struct
import subprocess
import sys
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

R = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(R), str(R / "tools"), str(R / "vendor")]
import warnings  # noqa: E402

warnings.simplefilter("ignore")
import analyze as A  # noqa: E402
import make_signals as S  # noqa: E402
import sl_plan as P  # noqa: E402
import soundlabd  # noqa: E402

DATA = R / "build/signals_app/data"
FS = P.RATE
rng = np.random.default_rng(1)
OWN = dict(P.FLAT, bass=13, treble=13, surround=1, fader=8, speed_volume=1)


def bell(f, fc, db, w):
    return db * np.exp(-0.5 * (np.log2(np.maximum(f, 1) / fc) / w) ** 2)


def amp(f, v):                              # the tone controls, 1 dB a step
    return bell(f, 60, v["bass"] - 10, 0.9) + bell(f, 900, v["mid"] - 10, 0.9) + bell(f, 9000, v["treble"] - 10, 0.9)


def filt(x, f_db, delay=0.0):
    N = len(x) + FS
    f = np.fft.rfftfreq(N, 1 / FS)
    return np.fft.irfft(np.fft.rfft(x, N) * 10 ** (f_db(f) / 20) * np.exp(-2j * np.pi * f * delay), N)[:len(x)]


ROOM = np.zeros(int(0.12 * FS))             # late sound: 25 dB down, gone in 60 ms
ROOM[int(0.005 * FS):] = 10 ** (-38 / 20) * rng.standard_normal(len(ROOM) - int(0.005 * FS)) * np.exp(-np.arange(len(ROOM) - int(0.005 * FS)) / (0.02 * FS))


def room(x, side):
    """Speaker to phone: 6 dB too much at 250 Hz, 5 too little at 3 kHz, 60 Hz as deep as it goes; the left one 1 ms nearer."""
    y = filt(x, lambda f: bell(f, 250, 6, 0.4) + bell(f, 3000, -5, 0.5) - 12 * np.log2(1 + (45 / np.maximum(f, 5)) ** 2) / 2, 0.003 if side == "L" else 0.004)
    return y + np.convolve(x, ROOM)[:len(x)] if len(x) < 1 << 18 else y + np.fft.irfft(np.fft.rfft(x, 2 * len(x)) * np.fft.rfft(ROOM, 2 * len(x)), 2 * len(x))[:len(x)]


def play(t, v, gain=0.05, ppm=40, lead=0.7):
    rng = np.random.default_rng(len(t.id) * 1000 + sum(map(ord, t.id)))
    if t.kind == "disc":
        x = S.disc()
        y = sum(room(x[:, c] * g, s) for c, g, s in ((0, 1, "L"), (1, 1, "R"), (2, 0.7, "L"), (3, 1.4, "L"), (4, 0.5, "L"), (5, 0.5, "R")))
    else:
        b = b"".join(soundlabd.render(t.kind, str(DATA)))
        x = np.frombuffer(b, "<i2").reshape(-1, 2) / 32768
        if v["surround"]:                   # some of the difference, later: what "wide" does to a stereo picture
            d = np.roll((x[:, 0] - x[:, 1]) * 0.4, int(0.012 * FS))
            x = x + np.stack([d, -d], 1)
        y = room(filt(x[:, 0], lambda f: amp(f, v)), "L") + room(filt(x[:, 1], lambda f: amp(f, v)), "R")
    y = y + 0.01 * y ** 2 / np.max(np.abs(y))
    y = np.concatenate([np.zeros(int(lead * FS)), y, np.zeros(FS)]) * gain
    if ppm:                                 # the phone's clock is quicker (4 times finer first: a straight line between samples dulls the treble)
        n = len(y)
        z = np.fft.irfft(np.fft.rfft(y), 4 * n) * 4
        y = np.interp(np.arange(0, n - 1, 1 - ppm * 1e-6) * 4, np.arange(4 * n), z)
    return y + 3e-5 * rng.standard_normal(len(y))


def wav(x):
    d = x.astype("<f4").tobytes()
    return b"RIFF" + struct.pack("<I", 36 + len(d)) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 3, 1, FS, FS * 4, 4, 32) + b"data" + struct.pack("<I", len(d)) + d


def main():
    bad = 0

    def check(what, ok, more=""):
        nonlocal bad
        bad += not ok
        print(("ok   " if ok else "FAIL ") + what, "" if ok else more)
    if not (DATA / "disc.ac3").exists():
        S.main(DATA)
    # the bitstream: another decoder must find six channels in it
    with tempfile.TemporaryDirectory() as d:
        Path(d, "x.spdif").write_bytes(b"".join(soundlabd.render("disc", str(DATA))))
        r = subprocess.run(["ffmpeg", "-v", "error", "-f", "spdif", "-i", d + "/x.spdif", "-f", "f32le", "-ac", "6", "-"], capture_output=True)
    y = np.frombuffer(r.stdout, "<f4").reshape(-1, 6)
    x = S.disc()
    lay, _ = P.layout("disc")
    e = []
    for w, route, db, at, n in lay[2:-2]:
        a = at + 32 * 1536
        seg = (y[a:a + n + 2000] ** 2).sum(axis=0)
        c = int(route[1])
        e.append(c == int(np.argmax(seg)) and seg[c] > (50 if c != 3 else 5) * (seg.sum() - seg[c]) and abs(10 * np.log10(seg[c] / (x[at:at + n, c] ** 2).sum())) < 1.0)
    check("disc.ac3 as IEC 61937: each sweep alone in its channel, at its level", len(y) > len(x) and all(e), e)

    rec = []
    vs = {t.id: dict(OWN, **P.values(t.profile, OWN)) for t in P.TAKES}
    with ThreadPoolExecutor(4) as ex:
        out = dict(zip([t.id + ".wav" for t in P.TAKES], ex.map(lambda t: wav(play(t, vs[t.id])), P.TAKES)))
    for t in P.TAKES:
        v = vs[t.id]
        rec.append(json.dumps({"id": t.id, "pos": t.pos, "file": t.id + ".wav", "clipped": 0, "spoilt": False, "car": {"volume": 15, "exact": True, "values": v}}))
    out["takes.jsonl"] = "\n".join(rec).encode()
    with tempfile.TemporaryDirectory() as d:
        z = Path(d) / "soundlab-test.zip"
        with zipfile.ZipFile(z, "w") as f:
            for n, b in out.items():
                f.writestr("soundlab-test/" + n, b)
        o = R / "build/report"
        subprocess.run([sys.executable, str(R / "tools/analyze.py"), str(z), "-o", str(o)], check=True, stdout=subprocess.DEVNULL)
    D = json.loads((o / "data.json").read_text())["takes"]
    C = A.CENTERS
    cu = lambda k, c="both": np.array(D[k]["curves"][c], float)      # noqa: E731
    at = lambda c, f: float(np.interp(np.log(f), np.log(C), c))      # noqa: E731
    check("every take was found, on its clock", all(r["sure"] > 8 and abs(r["clock_ppm"] - 40) < 15 for r in D.values()), {k: (r["sure"], r["clock_ppm"]) for k, r in D.items()})
    f = cu("flat")
    one = np.zeros(1 << 16)                 # the truth: the room's answer to one click, both speakers, computed without any of analyze.py's steps
    one[4800] = 1
    q = np.fft.rfftfreq(1 << 16, 1 / FS)
    pw = sum(np.abs(np.fft.rfft(room(one, s))) ** 2 for s in "LR") / 2
    want = np.array([10 * np.log10(pw[(q >= c * 2 ** (-1 / 12)) & (q < c * 2 ** (1 / 12))].mean()) for c in C])
    m = (C > 100) & (C < 12000)
    dif = (f - at(f, 1000)) - (want - at(want, 1000))
    check(f"the room's own curve, 100 Hz to 12 kHz: at most {np.max(np.abs(dif[m])):.1f} dB beside", np.max(np.abs(dif[m])) < 1.5, dif.round(1))
    for k, fc in (("bass_up", 60), ("mid_up", 900), ("treble_up", 9000)):
        g = at(cu(k) - f, fc)
        check(f"{k}: {g:+.1f} dB at {fc} Hz (+5 was made)", abs(g - 5) < 0.6)
    g = [at(cu("tones") - cu("asis"), q) for q in (60, 900, 9000)]
    check(f"bass and treble +3, mid 0: {[round(-q, 1) for q in g]}", abs(g[0] + 3) < 0.7 and abs(g[1]) < 0.8 and abs(g[2] + 3) < 0.7)
    q = np.max(np.abs((cu("again") - cu("asis"))[m]))
    check(f"the same again is the same ({q:.1f} dB, a short sweep against a long one)", q < 1.0)
    a = D["flat"]["arrival_ms"]
    check(f"the right speaker is 1 ms further away ({a['R'] - a['L']:.2f})", abs(a["R"] - a["L"] - 1) < 0.1)
    s = np.mean((cu("surround", "S") - cu("asis", "S"))[m])
    check(f"Surround off: the difference of the channels loses level ({s:+.1f} dB), what is the same in both does not", s < -0.5 and abs(np.mean((cu("surround", "M") - cu("asis", "M"))[m])) < 0.3)
    w = cu("wave_flat", "wave")
    check("noise and sweep agree", np.max(np.abs((A.shape(w) - A.shape(f))[m])) < 2.0, (A.shape(w) - A.shape(f)).round(1))
    c = [at(cu("speakers", f"c{i}"), 1000) for i in (0, 1, 2, 4, 5)]
    check(f"six channels: {[round(q - c[0], 1) for q in c]}", abs(c[1] - c[0]) < 1 and abs(c[2] - c[0] + 3) < 1 and abs(c[3] - c[0] + 6) < 1)
    t = (o / "report.md").read_text()
    check("the report has its parts", all(h in t for h in ("Can it be trusted", "Tonal balance", "What each setting", "Surround Sound switched", "Distortion", "six channels")) and "nan" not in t.lower(), t[:3000])

    # without Bluetooth: one long recording and the car's own times
    ids, x, ses, at_s = ("silence", "asis", "flat"), [], [], 0.0
    for i in ids:
        T = P.BY_ID[i]
        v = dict(OWN)
        v.update(P.values(T.profile, OWN))
        y = play(T, v, ppm=0, lead=0.0)
        gap = 2.3
        x += [3e-5 * rng.standard_normal(int(gap * FS)), y]
        ses.append(json.dumps({"e": "take", "id": i, "kind": T.kind, "secs": T.secs, "begun": 1000 + at_s + gap + rng.uniform(-0.3, 0.3), "volume": 15, "values": v}))
        at_s += gap + len(y) / FS
    with tempfile.TemporaryDirectory() as d:
        Path(d, "r.wav").write_bytes(wav(np.concatenate(x)))
        Path(d, "s.jsonl").write_text("\n".join(ses))
        subprocess.run([sys.executable, str(R / "tools/analyze.py"), d + "/r.wav", "--session", d + "/s.jsonl", "-o", d + "/o"], check=True, stdout=subprocess.DEVNULL)
        E = json.loads(Path(d, "o/data.json").read_text())["takes"]
    d = np.abs(np.array(E["flat"]["curves"]["both"], float) - f)[m]
    check(f"one long recording gives the same curves ({np.max(d):.1f} dB)", set(E) == set(ids) and np.max(d) < 1.0)
    sys.exit(bad > 0)


if __name__ == "__main__":
    main()
