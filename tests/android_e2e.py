#!/usr/bin/env python3
"""The Android app (debug build, over a wire: the emulator has no Bluetooth) with the real service on a stand-in car. Two takes in real time.
  android_e2e.py <adb serial of an EMULATOR> [folder for screenshots]"""
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path

os.environ["FAKE_REAL"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_service as T  # noqa: E402

SER = sys.argv[1]
assert SER.startswith("emulator-"), "an emulator only: this test clears the app's data"
OUT = Path(sys.argv[2] if len(sys.argv) > 2 else T.R / "build/android_e2e")
OUT.mkdir(parents=True, exist_ok=True)
ADB = "/opt/homebrew/share/android-commandlinetools/platform-tools/adb"
APP = "io.github.vladislavekimtcov.soundlab"
TAKES = ("tones", "wave_flat")
n = 0


def adb(*a, **k):
    return subprocess.run([ADB, "-s", SER, *a], capture_output=True, timeout=60, **k).stdout


def screen():
    if b"dumped" not in adb("shell", "rm -f /data/local/tmp/ui.xml; uiautomator dump /data/local/tmp/ui.xml"):
        return {}                   # it changes all the time: said() reads the log instead
    x = adb("shell", "cat /data/local/tmp/ui.xml").decode("utf-8", "replace")
    return {re.sub("&#10;", " ", t).replace("&amp;", "&").replace("&gt;", ">").replace("&apos;", "'"): ((int(a) + int(c)) // 2, (int(b) + int(d)) // 2)
            for t, a, b, c, d in re.findall(r'text="([^"]+)"[^>]*bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', x)}


def shot(name):
    global n
    (OUT / f"{n:02d}_{name}.png").write_bytes(adb("exec-out", "screencap", "-p"))
    n += 1


def see(what, secs=25, tap=False, name=None):
    end = time.time() + secs
    while time.time() < end:
        s = screen()
        for t, (x, y) in s.items():
            if what in t:
                if name:
                    shot(name)
                if tap:
                    adb("shell", f"input tap {x} {y}")
                return t
        time.sleep(0.3)
    shot("missing")
    raise AssertionError(f"not on the screen: {what!r}; there is {list(s)}")


def said(what, secs=30, name=None):
    end = time.time() + secs
    while time.time() < end:
        log = adb("logcat", "-d", "-s", "SoundLabUi:I").decode("utf-8", "replace")
        if what in log:
            if name:
                time.sleep(0.6)
                shot(name)
            return
        time.sleep(0.3)
    shot("missing")
    raise AssertionError(f"never shown: {what!r}\n{log[-1500:]}")


def main():
    t0 = time.time()
    adb("install", "-r", str(T.R / "android/build/soundlab-debug.apk"))
    adb("shell", "pm clear " + APP)
    adb("logcat", "-c")
    adb("shell", f"am start -n {APP}/.Main --ez wire true")
    see("While using the app", tap=True, name="permission")
    see("Open Apps > Sound Lab in the car", name="waiting")
    go = screen()["Measure another player"][1] - 209        # the button above the last one: 76 dp at the Pixel 3's density
    b = T.Bench(fast="1")
    adb("forward", "tcp:7180", "tcp:7180")
    w = socket.create_connection(("127.0.0.1", 7180))
    b.say("phone up Pixel 3")
    stop, seen = [False], []

    def car():                  # the screen's part: lines both ways
        try:
            for m in b.lines(600):
                if stop[0]:
                    return
                if m["t"] == "S":
                    continue
                seen.append(m)
                if m["t"] == "hello":
                    m["takes"] = [t for t in m["takes"] if t["id"] in TAKES]
                w.sendall((json.dumps(m) + "\n").encode())
        except (OSError, AssertionError) as e:
            seen.append({"t": "broken", "why": str(e)})

    def phone():
        try:
            for x in w.makefile("r"):
                b.say("P " + x.strip())
        except OSError:
            pass
    for f in (car, phone):
        threading.Thread(target=f, daemon=True).start()
    w.sendall(b'{"t": "who"}\n')
    see("Short, ", tap=True, name="connected")
    said("LEVEL|Loudness")
    said("LEVEL|Volume 15|", name="level")
    adb("shell", f"input tap 540 {go}")             # "Go on" is where "Ready" will be
    see("Ready", tap=True, name="place")
    said("RUN|Step 1 of 2|Bass", 40, name="take")
    see("Hold the phone at your head", 60, name="move")
    see("Ready", tap=True)
    said("RUN|Step 2 of 2", name="wave")
    see("Done", 60, name="done")
    T.end_ok(b)
    stop[0] = True
    z = adb("shell", "ls /sdcard/Download/SoundLab/*.zip").decode().split()[-1]
    (OUT / "got.zip").write_bytes(adb("exec-out", "cat " + z))
    with zipfile.ZipFile(OUT / "got.zip") as f:
        names = sorted(Path(x).name for x in f.namelist())
        d = Path(f.namelist()[0]).parent
        takes = [json.loads(x) for x in f.read(f"{d}/takes.jsonl").decode().splitlines()]
        ses = f.read(f"{d}/1_session.jsonl").decode()
    print(names)
    for t in takes:
        print({k: v for k, v in t.items() if k not in ("car", "microphones")}, t["car"]["values"]["bass"], "mics", len(t["microphones"]))
    assert [t["id"] for t in takes] == list(TAKES) and not any(t["spoilt"] for t in takes), [m for m in seen if m["t"] != "state"][-6:]
    assert '"e": "take"' in ses and "1_car.txt" in names and "talk.jsonl" in names
    crash = adb("logcat", "-d", "-b", "crash").decode()
    assert APP not in crash, crash[-2000:]
    b.close()
    print(f"android_e2e: ok ({time.time() - t0:.0f} s)")


if __name__ == "__main__":
    main()
