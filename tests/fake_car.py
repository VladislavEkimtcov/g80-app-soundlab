#!/usr/bin/env python3
"""A stand-in car for the tests. Its state is a folder ($FAKE_CAR): settings.json, volume, log.log (the car's log), sound.raw (all that was
played), calls (all that was sent).   fake_car.py set|snd|play"""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "vendor")]
D = os.environ["FAKE_CAR"]
P = lambda n: os.path.join(D, n)          # noqa: E731


def rd(n, other=""):
    try:
        with open(P(n)) as f:
            return f.read()
    except OSError:
        return other


def note(s):
    with open(P("calls"), "a") as f:
        f.write(s + "\n")


def setting(op):
    b = json.loads(rd("settings.json"))
    if op[0] == "get":
        return b
    if op[0] == "vol":
        v = [10] * 52
        v[47] = int(rd("volume", "15"))
        return v
    if op[0] == "set":
        note("set %d %d" % op[1:])
        if str(op[1]) not in rd("deaf").split():
            b[op[1]] = op[2]
            with open(P("settings.new"), "w") as f:
                json.dump(b, f)
            os.replace(P("settings.new"), P("settings.json"))
        return None
    return [1, 2, 3]


def snd():
    print("ok ready", flush=True)
    base = taken = None
    for x in sys.stdin:
        x = x.strip()
        note("snd " + x)
        p = x.split()
        if p[0] == "base":
            base = p[1]
        if p == ["main", "1"]:
            taken = 1
            print("ok main 0x61 0", flush=True)
        if p == ["main", "0"] or p == ["away"]:
            taken = None
    note("snd end" + (" back " + str(base) if taken else ""))


def play():
    note("play")
    n = 0
    with open(P("sound.raw"), "ab") as f:
        while True:
            d = sys.stdin.buffer.read(19200)
            if not d:
                break
            f.write(d)
            n += len(d)
            if n > 8 << 20 or os.environ.get("FAKE_REAL"):      # longer than any take: the endless noise, at its real speed
                time.sleep(len(d) / 192000)


if __name__ == "__main__":
    if sys.argv[1] == "set":
        import sl_set
        sl_set.GAP_S = 0.001
        sys.exit(sl_set.serve(setting))
    {"snd": snd, "play": play}[sys.argv[1]]()
