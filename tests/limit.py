#!/usr/bin/env python3
"""limit.py <seconds> <command ...>: runs it; when it takes longer, says which of its processes were left and where each Python stood, ends them, exit 124."""
import os
import signal
import subprocess
import sys
import time

p = subprocess.Popen(sys.argv[2:], start_new_session=True, env=dict(os.environ, PYTHONFAULTHANDLER="1"))
try:
    sys.exit(p.wait(float(sys.argv[1])))
except subprocess.TimeoutExpired:
    print("limit.py: not done after %s s, still running:" % sys.argv[1], flush=True)
    for l in subprocess.run(["ps", "-axo", "pgid=,pid=,ppid=,state=,etime=,command="], capture_output=True, text=True).stdout.splitlines():
        if l.split()[0] == str(p.pid):
            print(l[:300], flush=True)
    for s in (signal.SIGABRT, signal.SIGKILL):      # ABRT: Python writes down where it is
        try:
            os.killpg(p.pid, s)
        except OSError:
            break
        time.sleep(3)
    sys.exit(124)
