# -*- coding: utf-8 -*-
"""Everything the unit can say about its sound, as one text (car.txt). It only reads. Head unit Python 2.6; Python 3 for the tests."""
import glob
import os
import re
import signal
import subprocess
import threading

CAR_LOG = '/log_data/log/log.log'
SETTINGS_DB = '/app/data/app_settings/SettingsScreenSettings.db'
MAX = 60000
# the audio messages between the car's processor and the unit, and nothing else of the car's log: no names, no numbers, no places
AUDIO_LINE = re.compile(r'(MW to Micom|MICOM to MW)\(\d+\) ?: ?(0[123]|8[123]) (1[0-9a-f]) [0-9a-f ]+', re.I)


def run(cmd, secs=6.0):
    """The output of a shell command; it is killed after secs."""
    try:
        null = open(os.devnull, 'rb')
        p = subprocess.Popen(['/bin/sh', '-c', cmd], stdin=null, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, close_fds=True, preexec_fn=os.setsid)
        null.close()

        def kill():
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                pass
        t = threading.Timer(secs, kill)
        t.start()
        try:
            return p.communicate()[0][:MAX]
        finally:
            t.cancel()
    except Exception as e:               # noqa: B902
        return ('did not run: %s' % e).encode('utf-8', 'replace')


def read(path):
    try:
        f = open(path, 'rb')
        try:
            return f.read(MAX)
        finally:
            f.close()
    except (IOError, OSError) as e:
        return ('not read: %s' % e.strerror).encode('ascii', 'replace')


def audio_lines(path=CAR_LOG, last=400, back=3 * 1024 * 1024):
    try:
        f = open(path, 'rb')
        try:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - back))
            t = f.read(back).decode('ascii', 'replace')
        finally:
            f.close()
    except (IOError, OSError):
        return []
    out = []
    for x in t.split('\n'):
        m = AUDIO_LINE.search(x)
        if m:
            s = re.search(r'\[ *([0-9.]+)\]', x)
            out.append('%12s  %s' % (s.group(1) if s else '', m.group(0).strip()))
    return out[-last:]


def holders():
    """Which program has which sound device open. The unit's kernel has no /proc/asound/card*/pcm* (car, 2026-11-25), so this is all it tells
    about the sound of others; as meego only meego's own programs can be looked into."""
    out = []
    for p in glob.glob('/proc/[0-9]*/fd/*'):
        try:
            d = os.readlink(p)
        except OSError:
            continue
        if d.startswith('/dev/snd/pcm'):
            x = '%s: %s' % (d, read('/proc/%s/cmdline' % p.split('/')[2]).replace(b'\0', b' ').decode('ascii', 'replace').strip()[:200])
            if x not in out:
                out.append(x)
    return sorted(out)


def streams():
    """What each sound device does at this moment, as far as the kernel tells: rate, format, buffer, or only who has it open."""
    out = holders()
    for p in sorted(glob.glob('/proc/asound/card*/pcm*/sub*/hw_params')):
        t = read(p).decode('ascii', 'replace').strip()
        if t != 'closed':
            out.append('%s\n%s' % (p, t))
    return '\n'.join(out) or 'no open sound device seen (programs of other users cannot be seen)'


def snapshot(bus=''):
    """bytes. bus: meego's session bus address, for PulseAudio."""
    as_meego = "su meego -c \"%s DBUS_SESSION_BUS_ADDRESS='%s' %%s\"" % ('HOME=/home/meego', bus) if os.getuid() == 0 else '%s'
    parts = [('software', read('/etc/version.txt')), ('kernel', run('uname -a'))]
    for c in ('cards', 'devices', 'pcm', 'version', 'modules'):
        parts.append(('/proc/asound/' + c, read('/proc/asound/' + c)))
    parts.append(('playing now', streams().encode('ascii', 'replace')))
    for p in sorted(glob.glob('/proc/asound/card*/codec*')):
        parts.append((p, read(p)))
    for c in (0, 1):
        parts.append(('amixer -c %d' % c, run('amixer -c %d contents' % c)))
    for p in ('/etc/asound.conf', '/etc/pulse/daemon.conf', '/etc/pulse/default.pa', '/etc/pulse/system.pa'):
        parts.append((p, read(p)))
    parts.append(('pactl list', run(as_meego % 'pactl list')))
    parts.append(('AppSettings (24-36, 42, 72 are the sound: balance fader low mid high ratio powerbass powertreble surround active speed beep veq, quantumlogic, vip)', run("sqlite3 '%s' .dump" % SETTINGS_DB)))
    parts.append(('sound messages in the car\'s log', '\n'.join(audio_lines()).encode('ascii')))
    return b''.join([('\n===== %s\n' % n).encode('ascii', 'replace') + t.rstrip() + b'\n' for n, t in parts])
