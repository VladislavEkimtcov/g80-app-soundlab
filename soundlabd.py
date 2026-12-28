# -*- coding: utf-8 -*-
"""soundlabd: the measuring part of Sound Lab, the app's service (g80svc/1). The screen (soundlab.c) and the phone are only faces of it: they say
what to do in lines on a Unix socket, and this process plays, sets, logs and puts everything back.

    main thread      the sockets; it never waits
    session thread   one take after the other, in plain order (Session.run); every wait ends when somebody says stop
    helpers          sl_set.py (the settings), vendor/cp_snd.py (the source); both put the owner's things back when we die

From the screen, one per line:   phone up NAME | phone down | P <a line of the phone> | solo quick|all | stop | finish
To the screen:                   S <json: what to show> | P <a line for the phone>
The phone's lines are JSON objects with "t" (docs/PROTOCOL.md). Head unit Python 2.6; Python 3 for the tests."""
import array
import audioop
import base64
import errno
import json
import os
import select
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import zlib

_HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (os.path.join(_HERE, 'vendor'), _HERE):
    if _p not in sys.path:
        sys.path.append(_p)
import cp_clock  # noqa: E402,F401  (first: time.time() never jumps)
import cp_music  # noqa: E402
import cp_snd  # noqa: E402
import cp_tp  # noqa: E402
import sl_plan as plan  # noqa: E402
import sl_snap  # noqa: E402

VERSION = '0.1.0'
SOCK = os.environ.get('G80_SOUNDLAB_SOCK') or '/tmp/g80soundlab.sock'
APLAY = 'exec aplay -v -D %s -t raw -f S16_LE -r 48000 -c 2 --buffer-time=300000 --period-time=20000'
PCM, AC3 = 'hw:0,1', 'iec958:CARD=0,AES0=0x6,AES1=0x82,AES2=0x0,AES3=0x2'
VOL_MAX = 30                             # louder than this nothing is played: a sweep is a loud sound
VOL_MIN = 1
SETTLE_S, SURROUND_S = 0.8, 2.0          # after a change of a setting; the amplifier takes longer for Surround
IDLE_S = 90.0                            # nobody asks for the next take: everything goes back
FAST = float(os.environ.get('G80_SOUNDLAB_FAST') or 1)      # tests: waits for people are this much shorter


class Stop(Exception):
    """why: one word (stop, phone, driver, sound, loud, card, bus, player, disc); text: for a person."""

    def __init__(self, why, text):
        Exception.__init__(self, text)
        self.why, self.text = why, text


# ---------------------------------------------------------------- what is played
def burst(frame):
    """One AC-3 frame as IEC 61937: what a DVD player sends on S/PDIF."""
    n = len(frame)
    a = array.array('H', frame + b'\0' * (n & 1))
    a.byteswap()
    body = a.tostring() if hasattr(a, 'tostring') else a.tobytes()
    return struct.pack('<4H', 0xF872, 0x4E1F, 0x01 | (bytearray(frame[5:6])[0] & 7) << 8, n * 8) + body + b'\0' * (6144 - 8 - len(body))


def render(kind, data):
    """The bytes of a take, in pieces of about 0.1 s."""
    step = 4800
    if kind == 'disc':
        f = open(os.path.join(data, 'disc.ac3'), 'rb')
        try:
            size = 2560                  # 640 kbit/s at 48 kHz
            first = f.read(size)
            if first[:2] != b'\x0b\x77':
                raise IOError('disc.ac3 is damaged')
            for _i in range(32):         # a second of silence: the amplifier finds the format
                yield burst(first)
            while len(first) == size:
                if first[:2] != b'\x0b\x77':
                    raise IOError('disc.ac3 is damaged')
                yield burst(first)
                first = f.read(size)
        finally:
            f.close()
        return
    lay, total = plan.layout(kind)
    at = 0
    for what, route, db, start, n in lay:
        while at < start:
            k = min(step, start - at)
            yield b'\0' * (4 * k)
            at += k
        f = open(os.path.join(data, what + '.pcm'), 'rb')
        g = 10 ** (db / 20.0)
        l, r = {'L': (g, 0), 'R': (0, g), 'M': (g, g), 'S': (g, -g), 'P': (g, g)}[route]
        try:
            while at < start + n:
                k = min(step, start + n - at)
                d = f.read(k * (4 if route == 'P' else 2))
                if len(d) != k * (4 if route == 'P' else 2):
                    raise IOError('%s.pcm is too short' % what)
                yield audioop.mul(d, 2, g) if route == 'P' else audioop.tostereo(d, 2, l, r)
                at += k
        finally:
            f.close()
    while at < total:
        k = min(step, total - at)
        yield b'\0' * (4 * k)
        at += k


def noise(data, stopped, db):
    """The level check: the pink noise round and round, faded in, until stopped() says so."""
    f = open(os.path.join(data, 'pink.pcm'), 'rb')
    try:
        f.seek(4 * 9600)                 # its own fade
        i = 0
        while not stopped():
            d = f.read(4 * 2400)
            if len(d) < 4 * 2400 or f.tell() > 4 * (plan.PINK - 9600):
                f.seek(4 * 9600)
                continue
            i += 1
            yield audioop.mul(d, 2, 10 ** ((db - max(0, 30 - i)) / 20.0))
    finally:
        f.close()


class Player(object):
    """aplay fed by a thread. over: it ended (why: '' = the whole take was played)."""

    def __init__(self, device, pieces):
        self.over, self.why, self.stopped, self.begun = False, '', False, None
        self.null = open(os.devnull, 'r+b')
        self.err = tempfile.TemporaryFile()      # aplay -v: the rate and format the device really took, and its warnings
        cmd = os.environ.get('G80_SOUNDLAB_PLAY') or APLAY % device
        self.p = subprocess.Popen(['/bin/sh', '-c', cmd], stdin=subprocess.PIPE, stdout=self.null, stderr=self.err, close_fds=True)
        import fcntl
        fd = self.p.stdin.fileno()
        fcntl.fcntl(fd, fcntl.F_SETFD, fcntl.fcntl(fd, fcntl.F_GETFD) | fcntl.FD_CLOEXEC)
        self.pieces = pieces
        self.t = threading.Thread(target=self._run)
        self.t.setDaemon(True)
        self.t.start()

    def _run(self):
        try:
            try:
                fd = self.p.stdin.fileno()
                self.begun = time.time()
                for d in self.pieces:
                    while d and not self.stopped:
                        if self.p.poll() is not None:
                            raise IOError('the player ended by itself (%s)' % self.p.returncode)
                        if select.select([], [fd], [], 0.5)[1]:
                            d = d[os.write(fd, d[:4096]):]
                    if self.stopped:
                        break
                self.p.stdin.close()
                end = time.time() + (0.6 if self.stopped else 4.0)
                while self.p.poll() is None and time.time() < end:
                    time.sleep(0.02)
                if self.p.poll() is None:
                    self.p.kill()
                    self.p.wait()
                    if not self.stopped:
                        raise IOError('the player did not end')
                elif self.p.returncode and not self.stopped:
                    raise IOError('the player ended with %d' % self.p.returncode)
            except Exception as e:       # noqa: B902
                self.why = str(e) or 'error'
                try:
                    self.p.kill()
                    self.p.wait()
                except OSError:
                    pass
        finally:
            self.null.close()
            self.over = True

    def said(self):
        try:                             # pread is not in Python 2.6, and the player writes at the same offset: a second open file
            f = open('/proc/self/fd/%d' % self.err.fileno(), 'rb')
        except (IOError, OSError):
            return ''
        try:
            return f.read(4000).decode('ascii', 'replace').strip()
        finally:
            f.close()

    def stop(self):
        self.stopped = True
        self.t.join(3.0)


# ---------------------------------------------------------------- the owner's settings on the card
class Journal(object):
    """What must be put back, on the card before anything is changed. Two files, written one after the other: a card pulled out while one is
    written leaves the other whole."""
    NAMES = ('owner_settings.json', 'owner_settings_2.json')

    def __init__(self, folder):
        self.folder = folder

    def _write(self, d):
        t = json.dumps(d, sort_keys=True)
        t = json.dumps({'data': t, 'crc': zlib.crc32(t.encode('ascii')) & 0xFFFFFFFF}).encode('ascii')
        for n in self.NAMES:
            f = open(os.path.join(self.folder, n), 'wb')
            try:
                f.write(t)
                f.flush()
                os.fsync(f.fileno())
            finally:
                f.close()

    def changing(self, owner):
        self._write({'restored': 0, 'owner': owner})

    def restored(self):
        self._write({'restored': 1, 'owner': {}})

    def open(self):
        """The settings that a run before this one has not put back, or None."""
        for n in self.NAMES:
            try:
                f = open(os.path.join(self.folder, n), 'rb')
                try:
                    o = json.loads(f.read().decode('ascii'))
                finally:
                    f.close()
                t = o['data']
                if zlib.crc32(t.encode('ascii')) & 0xFFFFFFFF != o['crc']:
                    continue
                d = json.loads(t)
                if d['restored']:
                    return None
                own = dict((str(k), int(v)) for k, v in d['owner'].items())
                if own and not [k for k, v in own.items() if k not in plan.SETTINGS or not 0 <= v <= plan.SETTINGS[k][1]]:
                    return own
            except (IOError, OSError, ValueError, KeyError, TypeError, AttributeError):
                continue
        return None


# ---------------------------------------------------------------- the session
class Session(object):
    """Everything between "somebody wants a sound" and "all is as it was". Its thread is born with the first order and lives on."""

    def __init__(self, folder, data, log, tell_phone, tell_launcher=None, shares=False):
        self.folder, self.data, self.log, self.tell_phone, self.launcher = folder, data, log, tell_phone, tell_launcher
        self.shares = shares
        self.c = threading.Condition()
        self.orders, self.heard = [], []         # for the session thread: orders; lines (who, text) of helpers, launcher and phone
        self.halt = None                         # Stop to raise in the session thread's next wait
        self.dead = False
        self.phone = None                        # its hello
        self.show = {'state': 'idle', 'text': '', 'sub': '', 'n': 0, 'of': 0, 'until': 0, 'total': 0, 'vol': -1, 'bad': 0, 'take': '',
                     'pos': '', 'own': ''}
        self.ver = 0
        self.hand = self.snd = self.player = None
        self.source = None
        self.opened = self.taken = self.changed = self.granted = False
        self.owner = self.now = None
        self.raw = self.vols = None
        self.name, self.lines, self.snap = None, [], b''
        self.journal = Journal(folder) if folder else None
        self.t = threading.Thread(target=self._main)
        self.t.setDaemon(True)

    # -- from the main thread
    def order(self, *o):
        self.c.acquire()
        self.orders.append(o)
        self.c.notifyAll()
        self.c.release()

    def stop(self, why='stop', text='Stopped.'):
        self.c.acquire()
        if self.opened or self.orders:
            self.halt = Stop(why, text)
            self.orders = [o for o in self.orders if o[0] in ('finish', 'end')]
        self.c.notifyAll()
        self.c.release()

    def hear(self, who, line):
        self.c.acquire()
        self.heard.append((who, line))
        del self.heard[:-400]
        self.c.notifyAll()
        self.c.release()

    # -- waiting
    def wait(self, who, starts, secs, may_stop=True):
        """The next line of who that begins with one of starts; None after secs."""
        end = time.time() + secs
        self.c.acquire()
        try:
            while True:
                if may_stop and self.halt:
                    h, self.halt = self.halt, None
                    raise h
                for h in [h for h in self.heard if h[0] == who]:     # the others' lines stay for who waits for them
                    self.heard.remove(h)
                    if [s for s in starts if h[1].startswith(s)]:
                        return h[1]
                left = end - time.time()
                if left <= 0:
                    return None
                self.c.wait(min(left, 0.25))
                if may_stop:
                    self._watch()
        finally:
            self.c.release()

    def nap(self, secs, may_stop=True):
        self.wait('', (), secs, may_stop)

    def clear(self, who):
        self.c.acquire()
        self.heard = [h for h in self.heard if h[0] != who]
        self.c.release()

    def _watch(self):
        """The car's log: the driver chose something else, or the car speaks into our take."""
        if not self.taken or self.source is None:
            return
        for kind, a, b in self.source.poll():
            if kind == 'main' and a != cp_snd.OURS and a not in cp_music.TRANSIENT and a not in cp_snd.NOT_A_SOURCE:
                self.note('driver', source='0x%02x' % a)
                self.snd.put('away')
                self.taken = False
                raise Stop('driver', 'Another source was chosen in the car.')
            if kind == 'mix':
                self.note('car_voice', channel=a, on=b)
                self.disturbed = self.disturbed or bool(b)

    # -- telling
    def set(self, **k):
        self.c.acquire()
        self.show.update(k)
        self.ver += 1
        self.c.release()
        s = dict(self.show)
        s['t'] = 'state'
        s['left'] = max(0, round(s.pop('until') - time.time(), 1)) if s['until'] else 0
        self.tell_phone(s)

    def note(self, what, **k):
        """One line of session.jsonl, the record that goes home."""
        k.update(e=what, at=round(time.time(), 3))
        self.lines.append(json.dumps(k, sort_keys=True))

    # -- helpers
    def _ask(self, line, starts, secs=4.0, may_stop=True):
        self.clear('hand')                       # late answers to a question given up
        if not self.hand.put(line):
            raise Stop('bus', 'The car does not tell its sound settings.')
        r = self.wait('hand', starts + ('error',), secs, may_stop)
        if r is None or r.startswith('error'):
            self.log('hand: %s -> %s' % (line, r))
            return None
        return r

    def _start_hand(self, may_stop=True):
        if self.hand is not None and self.hand.alive():
            return
        self.clear('hand')
        fake = os.environ.get('G80_SOUNDLAB_SET')
        if fake:
            cmd, env = fake.split(), None
        else:
            cmd, env = as_meego(os.path.join(_HERE, 'sl_set.py'))
        if cmd is None:
            raise Stop('bus', 'The car is not ready yet. Try again in a minute.')
        self.hand = cp_music.LineProc('sl_set', cmd, env, lambda s: self.hear('hand', s), self.log)
        if not self.hand.start() or self.wait('hand', ('ok ready',), 8.0, may_stop) is None:
            self.hand.close()
            self.hand = None
            raise Stop('bus', 'The car does not tell its sound settings.')

    def read(self, may_stop=True):
        """The car's settings and volumes as they are at this moment."""
        r = self._ask('get', ('setup ',), 4.0, may_stop)
        self.raw = [int(x) for x in r.split()[1:]] if r else None
        self.now = plan.setup(self.raw or [])
        self.read_vol(may_stop)
        return self.now

    def read_vol(self, may_stop=True):
        r = self._ask('vol', ('vol ',), 4.0, may_stop)
        self.vols = [int(x) for x in r.split()[1:]] if r else None
        v = self.vols[plan.VOL_AT] if self.vols and len(self.vols) > plan.VOL_AT else -1
        if v != self.show['vol']:
            self.set(vol=v)
        return v

    def on_card(self, job, tries=1):
        """job() while the launcher lends the card for writing. False: it could not be written (also not at the last try, 1 s apart)."""
        for i in range(tries):
            if i:
                self.nap(1.0 * FAST, False)
            if self._on_card(job):
                return True
        return False

    def _on_card(self, job):
        if not self.folder:
            return False
        try:
            if self.launcher:
                self.clear('launcher')
                self.launcher('rw')
                r = self.wait('launcher', ('rw-ok', 'rw-fail'), 6.0, False)
                if r != 'rw-ok':
                    self.log('card: %s' % r)
                    return False
            try:
                if not os.path.isdir(self.folder):
                    os.makedirs(self.folder)
                job()
                return True
            finally:
                if self.launcher:
                    self.launcher('ro')
        except (IOError, OSError) as e:
            self.log('card: %s' % e)
            return False

    # -- open, change, close
    def open(self):
        """The settings are read, the car's sound is ours."""
        if self.opened:
            return
        self.disturbed = False
        self.opened = True
        self.set(state='open', text='Getting ready', sub='', bad=0)
        self.name = (self.phone or {}).get('session') or 'solo-%s' % time.strftime('%Y%m%d-%H%M%S')
        self.lines = []
        self.note('open', app=VERSION, car_clock=time.strftime('%Y-%m-%d %H:%M:%S'), phone=self.phone)
        self._start_hand()
        if self.read() is None:
            self.note('settings', raw=self.raw)
            raise Stop('bus', 'The car does not tell its sound settings.')
        self.owner = dict((k, self.now[k]) for k in plan.SETTINGS)
        self.note('settings', raw=self.raw, values=self.now, volumes=self.vols, when='before')
        self.set(own=' '.join('%s=%s' % (k, plan.shown(k, self.owner[k])) for k in plan.ORDER))
        self.clear('hand')
        self.hand.put('ask')
        while True:
            r = self.wait('hand', ('info',), 9.0)
            if r is None or r == 'info end':
                break
            self.note('car', text=r[5:])
        # before our own sound: how the music of this moment is played (a phone's stream shows its rate here)
        self.snap = sl_snap.snapshot(cp_tp.find_bus_address() if cp_tp.safe_address(cp_tp.find_bus_address()) else '')
        self._take_source()

    def _take_source(self):
        if self.shares:
            self.clear('launcher')
            self.launcher('audio want music driver')
            r = self.wait('launcher', ('audio yes music', 'audio no music'), 7.0)
            if r is not None and r.startswith('audio no'):
                raise Stop('sound', 'Another app speaks just now. Try again in a moment.')
            self.granted = True
        self.source = cp_music.SourceLog(os.environ.get('G80_SOUNDLAB_CARLOG') or cp_music.CAR_LOG)
        base = self.source.start()
        fake = os.environ.get('G80_SOUNDLAB_SND')
        cmd = (fake.split(), None) if fake else cp_music.snd_command(script=cp_snd.__file__.replace('.pyc', '.py'))
        if cmd is None:
            raise Stop('bus', 'The car is not ready yet. Try again in a minute.')
        self.clear('snd')
        self.snd = cp_music.LineProc('cp_snd', cmd[0], cmd[1], lambda s: self.hear('snd', s), self.log)
        if not self.snd.start() or self.wait('snd', ('ok ready',), 8.0) is None:
            raise Stop('sound', 'The car\'s sound cannot be switched.')
        if base is None:
            self.snd.put('query')
            r = self.wait('snd', ('last',), 3.0)
            if r and r.startswith('last 0x'):
                base = (int(r.split()[1], 16), 0)
        if base is None or base[0] == cp_snd.OURS:
            raise Stop('sound', 'Turn on the radio first, then start again.')
        if base[0] in cp_snd.DISC:
            raise Stop('disc', 'A disc plays. Turn on the radio first.')
        self.note('source', was='0x%02x' % base[0])
        self.snd.put('base 0x%02x %d' % base)
        self.taken = True
        self.snd.put('main 1')
        if self.wait('snd', ('ok main', 'refused', 'error'), 4.0) != 'ok main 0x61 0':
            raise Stop('sound', 'The car\'s sound cannot be switched.')
        self.nap(1.2 * FAST)

    def apply(self, profile):
        """The settings of a profile, and only what differs. The car's own answer afterwards is what counts, and what is written down."""
        want = dict(self.owner)
        want.update(plan.values(profile, self.owner))
        todo = [k for k in plan.ORDER if self.now[k] != want[k]]
        if todo and not self.changed:
            if not self.on_card(lambda: self.journal.changing(self.owner)):
                raise Stop('card', 'The card cannot be written. Nothing was changed.')
            self.changed = True
        for _i in range(2):
            for k in todo:
                self._ask('set %s %d' % (k, want[k]), ('ok set',))
            if todo:
                self.nap((SURROUND_S if 'surround' in todo else SETTLE_S) * FAST)
            if self.read() is None:
                raise Stop('bus', 'The car does not tell its sound settings.')
            todo = [k for k in plan.ORDER if self.now[k] != want[k]]
            if not todo:
                return True
        self.note('not_set', names=todo)
        return False

    def close(self, why):
        """Silent, settings back, source back, the record on the card and to the phone. Never raises, never waits long."""
        if not self.opened:
            return
        self.set(state='close', text='Putting your settings back', sub='', until=0)
        back = True
        try:
            if self.player is not None:
                self.player.stop()
                self.player = None
            if self.changed:
                back = self.put_back()
            if self.hand is not None and self.hand.alive() and self.read(False) is not None:
                self.note('settings', raw=self.raw, values=self.now, volumes=self.vols, when='after')
        except Exception:                # noqa: B902
            back = not self.changed
            self.log('close: %s' % traceback.format_exc())
        self.note('close', why=why, restored=back)
        if self.hand is not None:
            self.hand.close(3.0)
            self.hand = None
        if self.snd is not None:
            if self.taken:
                self.snd.put('main 0')
            self.snd.close(5.0)
            self.snd = None
        self.taken = False
        if self.granted:
            self.launcher('audio done music end')
            self.granted = False
        files = (('session.jsonl', ('\n'.join(self.lines) + '\n').encode('ascii')), ('car.txt', self.snap))

        def save():
            d = os.path.join(self.folder, 'sessions', ''.join([c for c in self.name if c.isalnum() or c in '-_'])[:60] or 'session')
            if not os.path.isdir(d):
                os.makedirs(d)
            for n, t in files:
                f = open(os.path.join(d, n), 'ab' if n == 'session.jsonl' else 'wb')
                try:
                    f.write(t)
                    f.flush()
                    os.fsync(f.fileno())
                finally:
                    f.close()
        saved = self.on_card(save, 3)
        for n, t in files:
            self.send_file(n, t)
        self.opened = False
        self.tell_phone({'t': 'closed', 'why': why, 'restored': back, 'saved': saved, 'settings': self.now})
        return back

    def put_back(self):
        """The helper checks with the car itself, three times. Then the journal is closed."""
        for _i in range(2):
            try:
                self._start_hand(False)
                if _i:                   # a new helper does not know them
                    self._ask('owner ' + ' '.join('%s %d' % kv for kv in self.owner.items()), ('ok owner',), 6.0, False)
                r = self._ask('back', ('back',), 15.0, False)
                if r == 'back ok':
                    self.changed = False
                    # left as it was, the journal would undo at the next start what the owner has changed since
                    if not self.on_card(self.journal.restored, 5):
                        self.log('the journal is still open')
                    return True
            except Stop:
                pass
            if self.hand is not None:
                self.hand.close(3.0)
                self.hand = None
        self.log('the settings are not back: %s' % self.owner)
        return False

    def after_crash(self):
        """The run before this one ended without putting the settings back (power off, card pulled out)."""
        own = self.journal.open() if self.journal else None
        if own is None:
            return
        self.log('settings of the run before are put back: %s' % own)
        self.owner, self.changed, ok = own, True, False
        for _i in range(20):             # early after the start the car's programs are not up yet
            try:
                self._start_hand(False)
                ok = self._ask('owner ' + ' '.join('%s %d' % kv for kv in own.items()), ('ok owner',), 6.0, False) is not None and self.put_back()
            except Stop:
                pass
            if ok or self.dead:
                break
            self.nap(6.0 * FAST, False)
        if self.hand is not None:
            self.hand.close()
            self.hand = None
        self.changed = False if ok else self.changed
        self.set(state='idle', text='Your sound settings are back as they were' if ok else 'Your sound settings could not be put back', bad=0 if ok else 1,
                 own=' '.join('%s=%s' % (k, plan.shown(k, own[k])) for k in plan.ORDER if k in own))

    def send_file(self, name, t):
        z = base64.b64encode(zlib.compress(t, 9)).decode('ascii')
        n = 3000
        parts = [z[i:i + n] for i in range(0, len(z), n)] or ['']
        for i, p in enumerate(parts):
            self.tell_phone({'t': 'file', 'name': name, 'n': i, 'of': len(parts), 'size': len(t), 'data': p})

    # -- the volume
    def volume(self, want=None):
        """Not above VOL_MAX, not off; with want: the knob is turned there. The person does it, we look."""
        end, v = time.time() + 45.0 * FAST, self.read_vol()
        while v < 0 or v > VOL_MAX or v < VOL_MIN or (want is not None and v != want):
            if time.time() > end:
                if want is not None and VOL_MIN <= v <= VOL_MAX:
                    return False
                raise Stop('loud' if v > VOL_MAX else 'sound', 'The volume is too high.' if v > VOL_MAX else 'The volume is off.')
            t = 'Turn the volume to %d' % want if want is not None else 'Turn the volume down to 15' if v > VOL_MAX else 'Turn the volume up to 15'
            self.set(state='turn', text=t, sub='It is %d now' % v if v >= 0 else '', until=end)
            self.nap(0.3)
            v = self.read_vol()
        return True

    # -- the orders
    def play(self, device, pieces, limit):
        self.player = p = Player(device, pieces)
        end, peeked = time.time() + limit, False
        while not p.over:
            self.nap(0.1)
            if not peeked and p.begun and time.time() - p.begun > 1.0:
                peeked = True
                self.note('stream', text=sl_snap.streams(), player=p.said())
            if time.time() > end:
                p.stop()
                raise Stop('player', 'The sound did not play.')
        self.player = None
        if p.why:
            self.log('player: %s %s' % (p.why, p.said()[-300:]))
            raise Stop('player', 'The sound did not play.')
        return p.begun

    def take(self, tid, n=0, of=0, solo=False):
        t = plan.BY_ID[tid]
        self.open()
        self.set(take=t.id, n=n, of=of, pos=t.pos, bad=0)
        self.set(state='set', text=t.name, sub='Setting the car', until=0)
        exact = self.apply(t.profile)
        if t.vol:
            was = self.read_vol()
            self.volume(max(5, was + t.vol))
        else:
            was = None
            self.volume()
        info = {'id': t.id, 'kind': t.kind, 'profile': t.profile, 'exact': exact, 'raw': self.raw, 'values': self.now, 'volume': self.show['vol'],
                'secs': round(t.secs, 3), 'n': n, 'of': of}
        self.disturbed = False
        if not solo:
            self.clear('phone')
            self.tell_phone(dict(info, t='rec'))
            r = self.wait('phone', ('recording', 'norec'), 8.0)
            if r != 'recording':
                raise Stop('phone', 'The phone does not record.')
        self.set(state='play', text=t.name, sub='Quiet, please', until=time.time() + t.secs + (1.4 if t.kind == 'disc' else 0.3), total=t.secs)
        begun = self.play(AC3 if t.kind == 'disc' else PCM, render(t.kind, self.data), t.secs + 12.0)
        self.nap((plan.TAIL if not solo else 0.3) * FAST)
        vol = self.read_vol()
        info.update(begun=round(begun, 3), volume_after=vol, disturbed=self.disturbed)
        self.note('take', **info)
        self.set(state='ready', sub='', until=0)
        if not solo:
            self.tell_phone(dict(info, t='end', ok=1))
        if was is not None:
            self.volume(was)
            self.set(state='ready', text='', sub='', until=0)

    def level(self):
        """Noise as loud as the measurement, until the phone is content (it says "level off"), 90 s at most."""
        self.open()
        self.volume()
        self.apply('asis')
        stop = [False]
        self.set(state='level', text='Turn the volume until the phone says Good', sub='', take='', until=time.time() + 90)
        self.player = p = Player(PCM, noise(self.data, lambda: stop[0], plan.PINK_DB))
        end = time.time() + 90
        self.clear('phone')
        try:
            while time.time() < end and self.wait('phone', ('level off',), 0.4) is None:
                if p.over:
                    raise Stop('player', 'The sound did not play.')
                v = self.read_vol()
                if v > VOL_MAX:
                    raise Stop('loud', 'The volume is too high.')
        finally:
            stop[0] = True
            p.stop()
            self.player = None
        self.note('level', volume=self.show['vol'])
        self.set(state='ready', text='', sub='', until=0)
        self.tell_phone({'t': 'level', 'volume': self.show['vol']})

    def look(self):
        """Another player is measured (a phone by CarPlay or Bluetooth): only what the car says at this moment; nothing is played or changed."""
        own = not self.opened
        if own:
            self.lines = []
            self._start_hand()
        self.read()
        log = cp_music.SourceLog(os.environ.get('G80_SOUNDLAB_CARLOG') or cp_music.CAR_LOG)
        log.start()
        r = {'raw': self.raw, 'values': self.now, 'volumes': self.vols, 'source': '0x%02x' % log.on[0] if log.on else '', 'stream': sl_snap.streams()}
        self.note('look', **r)
        if own:
            bus = cp_tp.find_bus_address()
            self.send_file('car.txt', sl_snap.snapshot(bus if cp_tp.safe_address(bus) else ''))
            self.hand.close()
            self.hand = None
        self.tell_phone(dict(r, t='look'))

    def solo(self, which):
        """No phone by Bluetooth: it only records, all in one, and the times and settings are in session.jsonl."""
        ts, pos = plan.pick(which), None
        self.phone = None
        self.open()
        self.volume()
        for i, t in enumerate(ts):
            if t.pos != pos:
                pos = t.pos
                self.set(state='place', text='Phone on the headrest, start its recorder' if pos == 'rest' else 'Sit there, move the phone round your head',
                         sub='', n=i + 1, of=len(ts), pos=pos, until=time.time() + 25 * FAST, total=25)
                self.nap(25 * FAST)
            self.take(t.id, i + 1, len(ts), solo=True)

    # -- the thread
    def _main(self):
        try:
            self.after_crash()
        except Exception:                # noqa: B902
            self.log(traceback.format_exc())
        while not self.dead:
            o = None
            self.c.acquire()
            end = time.time() + IDLE_S
            while not self.orders and not self.dead and not self.halt and (not self.opened or time.time() < end):
                self.c.wait(1.0)
            if self.orders and not self.halt:
                o = self.orders.pop(0)
            halt, self.halt = self.halt, None
            self.c.release()
            try:
                if self.dead:
                    break
                if halt:
                    raise halt
                if o is None:
                    raise Stop('idle', 'Nothing was measured for a while.')
                if o[0] == 'finish':
                    self._end('finish', '')
                else:
                    getattr(self, o[0])(*o[1:])
                    if o[0] == 'solo':
                        self._end('finish', '')
            except Stop as e:
                self._end(e.why, e.text)
            except Exception:            # noqa: B902
                self.log(traceback.format_exc())
                self._end('error', 'Something went wrong in Sound Lab.')
        self._end('quit', '')

    def _end(self, why, text):
        if text:
            self.log('ended: %s, %s' % (why, text))
        self.tell_phone({'t': 'over', 'why': why, 'text': text})
        back = self.close(why)
        self.c.acquire()
        self.halt = None
        self.c.release()
        done = {None: '', True: 'Your sound settings are back as they were', False: 'Your sound settings could not be put back'}[back]
        self.set(state='idle', text=text or done, sub=done if text else '', bad=int(back is False or (bool(text) and why not in ('stop', 'idle'))),
                 n=0, of=0, until=0, take='')


def as_meego(script):
    """(argv, env): as cp_music.snd_command, for one of our own files."""
    r = cp_music.snd_command(script=script)
    if r is None:
        return None, None
    argv, env = r
    if argv[0] == 'su':
        return argv[:-1] + [argv[-1].rsplit(' ', 1)[0]], env     # without "serve"
    return argv[:-1], env


# ---------------------------------------------------------------- the faces
class Face(object):
    """The screen's socket. One at a time: the newest."""

    def __init__(self, path):
        self.path = path
        try:
            os.unlink(path)
        except OSError:
            pass
        self.l = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.l.bind(path)
        os.chmod(path, 0o600)
        self.l.listen(2)
        self.s, self.inp, self.out = None, b'', b''
        self.lock = threading.Lock()
        self.wake = os.pipe()

    def put(self, line):
        """From any thread."""
        self.lock.acquire()
        if self.s is not None and len(self.out) < 4 * 1024 * 1024:
            self.out += line.encode('utf-8') + b'\n'
        self.lock.release()
        try:
            os.write(self.wake[1], b'x')
        except OSError:
            pass

    def step(self, extra, wait):
        """-> (the lines that came, None in it = the screen is gone; the readable ones of extra)"""
        r = [self.l, self.wake[0]] + extra + ([self.s] if self.s else [])
        r, w, _x = select.select(r, [self.s] if self.s and self.out else [], [], wait)
        got = []
        if self.wake[0] in r:
            os.read(self.wake[0], 4096)
        try:
            if self.s and self.s in w:
                self.lock.acquire()
                try:
                    self.out = self.out[self.s.send(self.out[:65536]):]
                finally:
                    self.lock.release()
            if self.s and self.s in r:
                d = self.s.recv(65536)
                if not d:
                    raise OSError('gone')
                x = (self.inp + d).split(b'\n')
                self.inp = x.pop()[-65536:]
                got = [y.decode('utf-8', 'replace') for y in x]
        except (socket.error, OSError) as e:
            if getattr(e, 'errno', None) not in (errno.EAGAIN, errno.EINTR):
                self._drop()
                got.append(None)
        if self.l in r:
            if self.s:
                self._drop()
                got.append(None)
            s = self.l.accept()[0]
            s.setblocking(0)
            self.lock.acquire()
            self.s, self.inp, self.out = s, b'', b''
            self.lock.release()
        return got, [x for x in extra if x in r]

    def _drop(self):
        self.lock.acquire()
        self.s.close()
        self.s, self.out = None, b''
        self.lock.release()


def hello():
    return {'t': 'hello', 'app': VERSION, 'positions': plan.POSITIONS, 'vol_max': VOL_MAX, 'track': round(plan.seconds('track'), 1),
            'takes': [{'id': t.id, 'name': t.name, 'kind': t.kind, 'pos': t.pos, 'secs': round(t.secs, 1), 'quick': t.quick} for t in plan.TAKES]}


class App(object):
    def __init__(self, folder, data, log, launcher=None, shares=False, sock=SOCK):
        self.face, self.log = Face(sock), log
        self.phone_up = False
        self.ses = Session(folder, data, log, self.to_phone, launcher, shares)
        self.seen = -1

    def to_phone(self, d):
        if self.phone_up:
            self.face.put(u'P ' + json.dumps(d, sort_keys=True))

    def from_phone(self, line):
        try:
            m = json.loads(line)
            t = m['t']
        except (ValueError, KeyError, TypeError):
            self.log('phone: not understood: %r' % line[:80])
            return
        s = self.ses
        if t == 'hello':
            s.phone = dict((str(k), m[k]) for k in ('name', 'app', 'raw', 'now', 'session', 'mic') if k in m)
            self.to_phone(hello())
            s.set()
        elif t == 'take' and m.get('id') in plan.BY_ID:
            s.order('take', str(m['id']), int(m.get('n') or 0), int(m.get('of') or 0))
        elif t == 'level':
            if m.get('on'):
                s.order('level')
            else:
                s.hear('phone', 'level off')
        elif t == 'look':
            s.order('look')
        elif t in ('recording', 'norec'):
            s.hear('phone', t)
        elif t == 'place':               # the phone tells the person where to sit; the car's screen says it, too
            s.set(state='place', text=str(m.get('text') or '')[:60], sub='', until=0)
        elif t == 'stop':
            s.stop()
        elif t == 'finish':
            s.order('finish')
        elif t == 'ping':
            self.to_phone({'t': 'pong'})
        else:
            self.to_phone({'t': 'error', 'text': 'unknown: %s' % str(t)[:40]})

    def line(self, x):
        s = self.ses
        if x is None:                    # the screen went (the app was closed): so did the phone's link
            self.phone_up = False
            s.stop('stop', 'Sound Lab was closed.')
        elif x.startswith('P '):
            self.from_phone(x[2:])
        elif x.startswith('phone up'):
            self.phone_up = True
        elif x == 'phone down':
            self.phone_up = False
            if s.opened and s.phone is not None:
                s.stop('phone', 'The link to the phone is gone.')
        elif x in ('solo quick', 'solo all'):
            s.order('solo', x.split()[1])
        elif x == 'stop':
            self.to_phone({'t': 'stopped'})
            s.stop()
        elif x == 'finish':
            s.order('finish')
        elif x == 'hi':
            self.seen = -1

    def tell(self):
        s = self.ses
        if s.ver != self.seen and self.face.s is not None:
            self.seen = s.ver
            d = dict(s.show)
            d['left'] = max(0, round(d.pop('until') - time.time(), 1)) if d['until'] else 0
            self.face.put(u'S ' + json.dumps(d, sort_keys=True))


def main():
    stop = [False]
    for sg in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sg, lambda _s, _f: stop.__setitem__(0, True))
    signal.signal(signal.SIGPIPE, signal.SIG_IGN)
    t0 = time.time()

    def log(s):
        sys.stderr.write('%8.1f %s\n' % (time.time() - t0, s))
        sys.stderr.flush()

    def ask(line):
        try:
            os.write(3, line.encode('ascii') + b'\n')
        except OSError:
            pass
    ctl = [3] if os.environ.get('G80_SERVICE') == '1' else []
    a = App(os.environ.get('G80_DATA_DIR'), os.path.join(os.environ.get('G80_APP_DIR') or os.path.dirname(_HERE), 'data'), log,
            ask if ctl else None, bool(ctl) and os.environ.get('G80_AUDIO') == '1')
    a.ses.t.start()
    log('ready')
    rest = b''
    try:
        while not stop[0]:
            try:
                got, ready = a.face.step(ctl, 0.5 if a.face.s else 5.0)
            except select.error:
                continue
            for x in got:
                a.line(x)
            if ready:
                try:
                    d = os.read(3, 4096)
                except OSError:
                    d = b''
                lines = (rest + d).split(b'\n')
                rest = lines.pop()[-200:]
                if not d or b'quit' in lines:
                    break
                for x in lines:
                    x = x.decode('ascii', 'replace')
                    if x.startswith('audio stop') or x.startswith('audio hold'):     # a take with somebody's voice in it is worth nothing
                        a.ses.stop('sound', 'Another app needed the sound.')
                    a.ses.hear('launcher', x)
            a.tell()
    finally:
        a.ses.dead = True
        a.ses.stop('quit', '')
        a.ses.order('end')
        a.ses.t.join(1.2)                # the launcher gives us a second; the helpers put things back also without us
        try:
            os.unlink(a.face.path)
        except OSError:
            pass
    return 0


if __name__ == '__main__':
    sys.exit(main())
