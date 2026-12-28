# -*- coding: utf-8 -*-
"""The hand on the car's sound settings (runs as meego: root cannot use meego's session bus). One command per line on stdin:

    get             all sound settings                                  -> 'setup 12 9 14 11 7 64 1 1 1 2 0 0 0 ...' (0x0210)
    vol             the volume of every source                          -> 'vol 13 10 ...' (0x0211)
    ask             what the car says about itself                      -> 'info amp ...', 'info option ...', 'info version ...', 'info status ...'
    set NAME VALUE  one setting, as the car's own Sound screen sends it (0x0114): only the names of sl_plan.SETTINGS, only their values,
                    and only after a "get" had an answer that makes sense: that answer is what is put back
    back            put back what "set" changed                         -> 'back ok' | 'back failed NAME ...'
    owner NAME VALUE ...    after a crash: these were the owner's, in place of the first "get"
The end of stdin (also when the service is killed) and SIGTERM do "back", too. The session of its own makes it outlive the service by that moment.
Head unit Python 2.6; Python 3 for the tests."""
import os
import select
import signal
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (os.path.join(_HERE, 'vendor'), _HERE):
    if _p not in sys.path:
        sys.path.append(_p)
import sl_plan  # noqa: E402

GAP_S = 0.12                             # the car's own screen waits 0.1 s between two
ASK = (('amp', 'LgeDBus_AskAMPVersion'), ('option', 'LgeDBus_AskSysOption'), ('version', 'LgeDBus_AskSysVersion'),
       ('status', 'LgeDBus_AskSysLastStatus'))


class Hand(object):
    """call(op): ('get',) and ('vol',) -> bytes without the command, ('set', number, value), ('info', method) -> bytes."""

    def __init__(self, call, say, sleep=time.sleep):
        self.call, self.say, self.sleep = call, say, sleep
        self.owner = None                # what the car had before us
        self.sent = {}

    def get(self):
        raw = self.call(('get',))
        d = sl_plan.setup(raw)
        if d is not None and self.owner is None:
            self.owner = dict((k, d[k]) for k in sl_plan.SETTINGS)
        return raw, d

    def set(self, name, value):
        num, top = sl_plan.SETTINGS[name]
        if self.owner is None:
            raise ValueError('the car has not told its own settings')
        if not 0 <= value <= top:
            raise ValueError('%s goes from 0 to %d' % (name, top))
        self.sent[name] = value          # before the call: a call that fails may have been heard
        self.call(('set', num, value))
        self.sleep(GAP_S)

    def back(self):
        """Until the car itself says that they are back; at most three rounds."""
        for _i in range(3):
            if not self.sent:
                return []
            for k in [k for k in sl_plan.ORDER if k in self.sent]:
                try:
                    self.call(('set', sl_plan.SETTINGS[k][0], self.owner[k]))
                except Exception:
                    pass
                self.sleep(GAP_S)
            self.sleep(GAP_S)
            try:
                d = sl_plan.setup(self.call(('get',)))
            except Exception:
                d = None
            if d is not None:
                for k in list(self.sent):
                    if d[k] == self.owner[k]:
                        del self.sent[k]
        return sorted(self.sent)

    def line(self, x):
        p = x.split()
        c = p[0] if p else ''
        if c == 'get' and len(p) == 1:
            self.say('setup ' + ' '.join('%d' % b for b in self.get()[0]))
        elif c == 'vol' and len(p) == 1:
            self.say('vol ' + ' '.join('%d' % b for b in self.call(('vol',))))
        elif c == 'ask' and len(p) == 1:
            for k, m in ASK:
                try:
                    self.say('info %s %s' % (k, ' '.join('%d' % b for b in self.call(('info', m)))))
                except Exception:
                    self.say('info %s no answer' % k)
            self.say('info end')
        elif c == 'set' and len(p) == 3 and p[1] in sl_plan.SETTINGS and p[2].isdigit():
            self.set(p[1], int(p[2]))
            self.say('ok set %s %s' % (p[1], p[2]))
        elif c == 'owner' and len(p) > 2 and len(p) % 2:
            d = dict(zip(p[1::2], p[2::2]))
            if [k for k, v in d.items() if k not in sl_plan.SETTINGS or not v.isdigit() or int(v) > sl_plan.SETTINGS[k][1]]:
                raise ValueError('not settings')
            self.get()
            if self.owner is None:
                raise ValueError('the car has not told its own settings')
            for k, v in d.items():
                self.owner[k] = int(v)
                self.sent[k] = -1
            self.say('ok owner')
        elif c == 'back' and len(p) == 1:
            left = self.back()
            self.say('back ' + ('failed ' + ' '.join(left) if left else 'ok'))
        else:
            self.say('error unknown %s' % c[:20])


def dbus_caller():
    import dbus
    import dbus.bus
    bus = dbus.bus.BusConnection(os.environ['DBUS_SESSION_BUS_ADDRESS'])
    audio = dbus.Interface(bus.get_object('com.lge.car.micom', '/', introspect=False), 'com.lge.car.micom.audioif')

    def call(op):
        if op[0] == 'set':
            audio.ProcessAudioControlMessage(dbus.UInt16(0x0114), dbus.Byte(op[1]), dbus.Byte(op[2]), ignore_reply=True)
            bus.flush()
            return None
        if op[0] == 'info':
            return [int(b) & 0xFF for b in bus.call_blocking('com.lge.car.micom', '/SysInfo', 'com.lge.car.micom.sysinfo', op[1], '', (), timeout=2.0)]
        cmd = 0x0210 if op[0] == 'get' else 0x0211
        r = [int(x) for x in audio.ProcessAudioControlMessage(dbus.UInt16(cmd), timeout=2.0)]
        if r[:1] != [cmd | 0x8000]:
            raise RuntimeError('not the answer to %04x' % cmd)
        return r[1:]
    return call


def serve(call=None, fd=0, out=None):
    out = out or sys.stdout

    def say(s):
        try:
            out.write(s + '\n')
            out.flush()
        except (IOError, OSError, ValueError):
            pass                         # nobody listens any more: the settings go back all the same
    stop = [False]
    try:
        os.setsid()                      # a kill of the service's group must not take the way back with it
    except (OSError, AttributeError):
        pass
    for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(s, lambda _s, _f: stop.__setitem__(0, True))
    signal.signal(signal.SIGPIPE, signal.SIG_IGN)
    try:
        h = Hand(call or dbus_caller(), say)
    except Exception:
        say('error no session bus: %s' % str(sys.exc_info()[1]).replace('\n', ' ')[:120])
        return 2
    say('ok ready')
    buf = b''
    try:
        while not stop[0]:
            try:
                if not select.select([fd], [], [], 1.0)[0]:
                    continue
                d = os.read(fd, 4096)
            except (select.error, OSError):
                continue
            if not d:
                break
            lines = (buf + d).split(b'\n')
            buf = lines.pop()[:400]
            for x in lines:
                if stop[0]:
                    break
                try:
                    h.line(x.decode('ascii', 'replace'))
                except Exception:
                    say('error %s: %s' % (x.decode('ascii', 'replace')[:20], str(sys.exc_info()[1]).replace('\n', ' ')[:120]))
    finally:
        if h.sent:
            left = h.back()
            say('back ' + ('failed ' + ' '.join(left) if left else 'ok'))
    return 0


if __name__ == '__main__':
    sys.exit(serve())
