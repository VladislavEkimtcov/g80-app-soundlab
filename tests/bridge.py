#!/usr/bin/env python3
"""bridge.py: plays the launcher's part of "bt" (g80-platform spec 30 section 13) for the tests: one real "g80launcher --bt" for each "on",
on the module that bt_sim.py plays.
  bridge.py <dir of bt_sim> <program> [args]      runs the program with this on its fd 3 (tests/run_ui.sh)"""
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

PLAT = Path(os.environ.get("G80_PLATFORM") or Path(__file__).resolve().parents[2] / "g80-platform")
HELPER = str(PLAT / "build/host/launcher/g80launcher")
SIM = str(PLAT / "emulator/bt_sim.py")


class Bridge:
    def __init__(self, d, send):        # send(line): to the app, without "bt "
        self.send, self.p, self.lock = send, None, threading.Lock()
        self.uart, self.phone = (Path(d) / "uart").read_text().split()
        threading.Thread(target=self.beat, daemon=True).start()

    def beat(self):
        while True:
            self.say("hb")
            time.sleep(1)

    def say(self, t):
        with self.lock:
            if self.p and self.p.poll() is None:
                try:
                    self.p.stdin.write((t + "\n").encode())
                    self.p.stdin.flush()
                except OSError:
                    pass

    def read(self, p):
        for l in p.stdout:
            l = l.decode().rstrip("\n")
            if not l.startswith("held "):
                try:
                    self.send(l)
                except (OSError, ValueError):       # the app has gone
                    pass

    def line(self, t):
        if t == "on":
            if self.p:
                self.reader.join(10)    # the last one is on its way out
            self.p = subprocess.Popen([HELPER, "--bt", "--uart", self.uart, "--phone", self.phone], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      env=dict(os.environ, G80_BT_PHONES="1"))      # app.json "bluetooth": "phone"
            self.reader = threading.Thread(target=self.read, args=(self.p,), daemon=True)
            self.reader.start()
        elif not self.p or self.p.poll() is not None:
            self.send("gone off" if t == "off" else f"done {t.split()[0]} off")
        else:
            self.say("quit" if t == "off" else t)

    def end(self):
        self.say("quit")
        if self.p:
            self.p.wait(10)


def main():
    a, b = socket.socketpair()
    env = dict(os.environ, G80_BT="1")

    def pre():
        os.dup2(b.fileno(), 3)
    app = subprocess.Popen(sys.argv[2:], env=env, pass_fds=(3,), preexec_fn=pre)
    b.close()
    br = Bridge(sys.argv[1], lambda l: a.sendall(f"bt {l}\n".encode()))
    try:
        for l in a.makefile("r"):
            if l.startswith("bt "):
                br.line(l[3:].rstrip("\n"))
    except OSError:
        pass
    rc = app.wait()
    br.end()
    sys.exit(rc)


if __name__ == "__main__":
    main()
