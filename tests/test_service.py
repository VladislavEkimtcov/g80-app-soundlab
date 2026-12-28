#!/usr/bin/env python3
"""soundlabd.py as a process, with a stand-in car (fake_car.py), a stand-in launcher on fd 3 and this file as screen and phone."""
import base64
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

R = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(R))
import sl_plan as P  # noqa: E402

PY = os.environ.get("G80_TEST_PYTHON") or sys.executable
OWN = [12, 9, 14, 11, 7, 64, 1, 1, 1, 2, 0, 0, 0, 0, 0, 0]      # made up; nothing in it is flat
LOG = "Dec 28 10:00:00 unit MMus[812]: [ 100.123] MW to Micom(6) : 01 10 00 02 %02x 00\n"


class Bench:
    def __init__(self, own=OWN, volume=15, data=None, fast="0.05"):
        self.d = Path(tempfile.mkdtemp(prefix="sl"))
        self.car = self.d / "car"
        self.car.mkdir()
        self.docs = self.d / "docs"
        (self.car / "settings.json").write_text(json.dumps(own))
        self.vol(volume)
        (self.car / "log.log").write_text(LOG % 0x01)
        self.fast, self.mine, self.heard, self.rwfail, self.svc = fast, None, [], False, None
        self.start()

    def vol(self, v):
        (self.car / "volume").write_text(str(v))

    def start(self):
        a, b = socket.socketpair()
        fake = f"{sys.executable} {R}/tests/fake_car.py "
        env = dict(os.environ, FAKE_CAR=str(self.car), G80_SOUNDLAB_SET=fake + "set", G80_SOUNDLAB_SND=fake + "snd", G80_SOUNDLAB_PLAY="exec " + fake + "play",
                   G80_SOUNDLAB_CARLOG=str(self.car / "log.log"), G80_SOUNDLAB_SOCK=str(self.d / "s"), G80_SERVICE="1", G80_AUDIO="1", G80_DATA_DIR=str(self.docs),
                   G80_APP_DIR=str(R / "build" / "signals_app"), G80_SOUNDLAB_FAST=self.fast, PYTHONDONTWRITEBYTECODE="1", PYTHONWARNINGS="ignore")

        def pre():
            os.dup2(b.fileno(), 3)
            os.set_inheritable(3, True)
        self.err = open(self.d / "err", "ab")
        self.p = subprocess.Popen([PY, str(R / "soundlabd.py")], env=env, preexec_fn=pre, close_fds=False, stderr=self.err)
        b.close()
        self.l = a
        self.lb = b""
        for _ in range(200):
            if (self.d / "s").exists():
                break
            time.sleep(0.02)
        self.s = socket.socket(socket.AF_UNIX)
        for _ in range(100):
            try:
                self.s.connect(str(self.d / "s"))
                break
            except OSError:
                time.sleep(0.02)
        self.buf = b""

    def refuse(self):
        """rwfail: True = always, a number = that many times."""
        r = bool(self.rwfail)
        if r and self.rwfail is not True:
            self.rwfail -= 1
        return r

    def launcher(self):
        import select
        while select.select([self.l], [], [], 0)[0]:
            d = self.l.recv(4096)
            if not d:
                return
            *x, self.lb = (self.lb + d).split(b"\n")
            for y in x:
                y = y.decode()
                self.heard.append(y)
                a = {"rw": "rw-fail read-only" if self.refuse() else "rw-ok", "ro": "ro-ok", "audio want music driver": "audio yes music"}.get(y)
                if a:
                    self.l.sendall(a.encode() + b"\n")

    def say(self, s):
        self.s.sendall(s.encode() + b"\n")

    def phone(self, **k):
        self.say("P " + json.dumps(k))

    def lines(self, secs=20, react=True):
        """Lines to the phone (dicts) and to the screen ({'t': 'S'}), as they come; the launcher's part is played meanwhile."""
        end = time.time() + secs
        self.s.settimeout(0.02)
        while time.time() < end:
            self.launcher()
            try:
                d = self.s.recv(65536)
                assert d, "the service hung up"
                self.buf += d
            except socket.timeout:
                pass
            while b"\n" in self.buf:
                x, self.buf = self.buf.split(b"\n", 1)
                k, _, j = x.decode().partition(" ")
                m = json.loads(j)
                if k == "S":
                    m["t"] = "S"
                yield m
        raise AssertionError("nothing in %d s; %s" % (secs, (self.d / "err").read_text()[-1500:]))

    def until(self, t, secs=20, **k):
        for m in self.lines(secs):
            if m["t"] == "rec":
                self.phone(t="recording")
            if m["t"] == "over" and t not in ("over", "closed", "S"):
                raise AssertionError(m)
            if m["t"] == t and all(m.get(a) == b for a, b in k.items()):
                return m

    def hello(self, session="t1"):
        self.say("phone up Pixel")
        self.phone(t="hello", name="Pixel", session=session)
        return self.until("hello")

    def own(self):
        return json.loads((self.car / "settings.json").read_text())

    def calls(self):
        p = self.car / "calls"
        return p.read_text().split("\n") if p.exists() else []

    def close(self):
        if self.p.poll() is None:
            self.p.terminate()
            self.p.wait(10)
        self.s.close()
        self.l.close()
        self.err.close()
        shutil.rmtree(self.d)


def end_ok(b, want=OWN):
    for _ in range(150):
        if b.own() == want:
            break
        time.sleep(0.02)
    assert b.own() == want, b.own()


def normal(b):
    h = b.hello()
    assert [t["id"] for t in h["takes"]] == [t.id for t in P.TAKES]
    b.phone(t="take", id="asis", n=1, of=3)
    e = b.until("end")
    assert e["raw"] == OWN and e["volume"] == 15 and e["exact"] and not [c for c in b.calls() if c.startswith("set")], "the first take changes nothing"
    n = P.layout("full")[1] * 4
    assert (b.car / "sound.raw").stat().st_size == n
    b.phone(t="take", id="flat", n=2, of=3)
    e = b.until("end", id="flat")
    assert e["raw"][:5] == [10] * 5 and e["raw"][6:8] == [0, 0] and e["raw"][5] == 64 and e["raw"][8:10] == [1, 2]
    j = json.loads((b.docs / "owner_settings.json").read_text())
    assert json.loads(j["data"])["restored"] == 0
    b.phone(t="take", id="surround", n=3, of=3)
    assert b.until("end", id="surround")["raw"] == OWN[:7] + [0] + OWN[8:], "only Surround differs from the owner's"
    b.phone(t="finish")
    files = {}
    for m in b.lines():
        if m["t"] == "file":
            files.setdefault(m["name"], []).append(m["data"])
        if m["t"] == "closed":
            break
    assert m["restored"] and m["saved"]
    end_ok(b)
    got = {k: zlib.decompress(base64.b64decode("".join(v))) for k, v in files.items()}
    assert (b.docs / "sessions/t1/session.jsonl").read_bytes() == got["session.jsonl"] and b"===== software" in got["car.txt"]
    ev = [json.loads(x) for x in got["session.jsonl"].splitlines()]
    assert [e["id"] for e in ev if e["e"] == "take"] == ["asis", "flat", "surround"]
    assert b.calls()[-2:] == ["snd end", ""] and "snd main 0" in b.calls()
    b.launcher()
    assert b.heard[-1] == "ro" and "audio done music end" in b.heard
    assert json.loads(json.loads((b.docs / "owner_settings.json").read_text())["data"])["restored"] == 1
    kinds = {int(c.split()[1]) for c in b.calls() if c.startswith("set ")}
    assert kinds <= {0, 1, 2, 3, 4, 6, 7, 10}, kinds


def flat_playing(b, tid="wave_flat"):
    """In the middle of a take with other settings."""
    b.hello()
    b.phone(t="take", id="flat", n=1, of=9)
    b.until("end")
    assert b.own() != OWN


def stopped(b):
    flat_playing(b)
    b.phone(t="stop")
    assert b.until("over")["why"] == "stop"
    assert b.until("closed")["restored"]
    end_ok(b)


def phone_gone(b):
    flat_playing(b)
    b.say("phone down")
    b.until("S", state="idle")
    end_ok(b)


def screen_gone(b):
    flat_playing(b)
    b.s.close()
    end_ok(b)


def killed(b):                              # the helper outlives the service and puts everything back
    flat_playing(b)
    b.p.send_signal(signal.SIGKILL)
    end_ok(b)
    time.sleep(0.2)
    assert [c for c in b.calls() if c.startswith("snd end back")], "the source is given back"


def told_to_quit(b):
    flat_playing(b)
    t = time.time()
    b.l.sendall(b"quit\n")
    b.p.wait(5)
    assert time.time() - t < 2.5
    end_ok(b)


def power_off(b):                           # everything dies at once: the next start puts it back from the card
    flat_playing(b)
    out = subprocess.run(["pgrep", "-f", str(R / "tests/fake_car.py")], capture_output=True, text=True).stdout.split()
    for pid in out:
        e = subprocess.run(["ps", "-o", "ppid=", "-p", pid], capture_output=True, text=True).stdout.strip()
        if e == str(b.p.pid):
            os.kill(int(pid), signal.SIGKILL)
    b.p.kill()
    b.p.wait()
    time.sleep(0.1)
    assert b.own() != OWN
    (b.docs / "owner_settings.json").write_bytes(b"\0" * 80)       # and the first file did not survive
    b.start()
    b.until("S", text="Your sound settings are back as they were")
    assert b.own() == OWN
    b.p.kill()
    b.p.wait()
    c = len(b.calls())
    b.start()                               # once is enough
    time.sleep(0.6)
    assert len(b.calls()) == c


def no_card(b):
    b.rwfail = True
    b.hello()
    b.phone(t="take", id="flat", n=1, of=1)
    assert b.until("over")["why"] == "card"
    assert not [c for c in b.calls() if c.startswith("set")]


def card_late(b):                           # the card refuses for a moment at the end: the journal is closed all the same
    b.hello()
    b.phone(t="take", id="flat", n=1, of=1)
    b.until("end")
    b.rwfail = 3
    b.phone(t="finish")
    m = b.until("closed", 40)
    assert m["restored"] and m["saved"], m
    assert b.rwfail == 0
    end_ok(b)
    b.p.kill()
    b.p.wait()
    c = len(b.calls())
    b.start()                               # nothing is "put back" over what the owner has by now
    time.sleep(0.6)
    assert len(b.calls()) == c


def no_answer(b):                           # zeros or nothing: nothing is ever written
    b.hello()
    b.phone(t="take", id="flat", n=1, of=1)
    assert b.until("over")["why"] == "bus"
    assert not [c for c in b.calls() if c.startswith(("set", "snd", "play"))]


def deaf(b):                                # the car does not take one setting: the take says so
    (b.car / "deaf").write_text("7")
    b.hello()
    b.phone(t="take", id="flat", n=1, of=1)
    e = b.until("end")
    assert e["exact"] is False and e["raw"][7] == 1
    b.phone(t="finish")
    assert b.until("closed")["restored"]
    end_ok(b)


def too_loud(b):
    b.hello()
    b.phone(t="take", id="asis", n=1, of=1)
    b.until("state", state="turn")
    assert "play" not in b.calls()
    b.vol(14)
    assert b.until("end")["volume"] == 14
    b.phone(t="take", id="quieter", n=1, of=1)
    m = b.until("state", state="turn")
    assert m["text"] == "Turn the volume to 8"
    b.vol(8)
    assert b.until("end")["volume"] == 8
    b.until("state", state="turn", text="Turn the volume to 14")
    b.vol(14)
    b.until("state", state="ready", text="")


def driver(b):                              # another source in the middle: it stays, and the settings go back
    flat_playing(b)
    with open(b.car / "log.log", "a") as f:
        f.write(LOG % 0x61 + LOG % 0x05)
    b.phone(t="level", on=1)
    assert b.until("over")["why"] == "driver"
    b.until("closed")
    end_ok(b)
    assert "snd away" in b.calls() and "snd main 0" not in b.calls()


def level(b):
    b.hello()
    b.phone(t="level", on=1)
    b.until("state", state="level")
    time.sleep(0.4)
    b.phone(t="level", on=0)
    assert b.until("level")["volume"] == 15
    b.phone(t="look")
    m = b.until("look")
    assert m["raw"] == OWN and m["source"] == "0x01"


def alone(b):                               # no phone, no human: it ends by itself
    b.say("solo quick")
    seen = set()
    for m in b.lines(55):
        if m["t"] == "S":
            seen.add((m["state"], m["n"]))
            if m["state"] == "idle" and len(seen) > 5:
                break
    assert m["text"] == "Your sound settings are back as they were" and max(n for _, n in seen) == len(P.pick("quick"))
    end_ok(b)
    s = list((b.docs / "sessions").iterdir())
    assert len(s) == 1 and s[0].name.startswith("solo-")


def nonsense(b):
    b.hello()
    for x in ("P nonsense", "P []", 'P {"t":"take","id":"x"}', 'P {"t":"dance"}', "solo everything", ""):
        b.say(x)
    b.until("error")
    b.phone(t="ping")
    b.until("pong")


CASES = [(alone, {}), (normal, {}), (stopped, {}), (phone_gone, {}), (screen_gone, {}), (killed, {}), (told_to_quit, {}), (power_off, {}), (no_card, {}), (card_late, {}),
         (no_answer, {"own": [0] * 5}), (deaf, {}), (too_loud, {"volume": 40, "fast": "0.5"}), (driver, {}), (level, {}), (nonsense, {})]


def one(c):
    f, k = c
    t, b = time.time(), Bench(**k)
    try:
        f(b)
        return f.__name__, None, time.time() - t
    except Exception as e:      # noqa: BLE001
        return f.__name__, f"{type(e).__name__}: {e}\n{(b.d / 'err').read_text()[-1200:]}", time.time() - t
    finally:
        b.close()


def main():
    pick = sys.argv[1:]
    d = R / "build/signals_app/data"
    if not (d / "disc.ac3").exists():
        subprocess.run([sys.executable, str(R / "tools/make_signals.py"), str(d)], check=True)
    with ThreadPoolExecutor(8) as ex:
        res = list(ex.map(one, [c for c in CASES if not pick or c[0].__name__ in pick]))
    for n, e, t in res:
        print(f"{'FAIL' if e else 'ok  '} {n} ({t:.1f} s)" + (f"\n     {e}" if e else ""))
    sys.exit(any(e for _, e, _ in res))


if __name__ == "__main__":
    main()
