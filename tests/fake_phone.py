#!/usr/bin/env python
"""The phone for the tests: the protocol of docs/PROTOCOL.md on stdin/stdout, behind the serial link of bt_sim.py. Also on the unit (Python 2.6).
  fake_phone.py [take,take...] [folder]     in the folder: got.jsonl (all that the car said), car.txt, session.jsonl"""
import base64
import json
import os
import sys
import time
import zlib

todo = (sys.argv[1] if len(sys.argv) > 1 else 'tones,speakers').split(',')
d = sys.argv[2] if len(sys.argv) > 2 else '/tmp/slphone'
files = {}
if not os.path.isdir(d):
    os.makedirs(d)


def put(name, b, mode):
    f = open(os.path.join(d, name), mode)
    f.write(b)
    f.close()


def say(**k):
    sys.stdout.write(json.dumps(k) + '\n')
    sys.stdout.flush()


def take(i):
    if i < len(todo):
        say(t='take', id=todo[i], n=i + 1, of=len(todo))
    else:
        say(t='finish')


def main():
    i = 0
    while True:
        x = sys.stdin.readline()
        if not x:
            return
        m = json.loads(x)
        put('got.jsonl', x.encode('utf-8') if str is not bytes else x, 'ab')
        t = m['t']
        if t == 'who':                                  # a new link: from the start
            i = 0
            say(t='hello', name='Pixel 3', app='test', session='e2e', raw=1)
        elif t == 'hello':
            take(0)
        elif t == 'rec':
            say(t='recording')
        elif t == 'end':
            i += 1
            take(i)
        elif t == 'over' and m['why'] == 'parked':      # nobody has said "I'm a passenger" yet
            time.sleep(2)
            take(i)
        elif t == 'file':
            files.setdefault(m['name'], []).append(m['data'])
            if len(files[m['name']]) == m['of']:
                put(m['name'], zlib.decompress(base64.b64decode(''.join(files[m['name']]).encode('ascii'))), 'wb')


main()
