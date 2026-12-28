# -*- coding: utf-8 -*-
"""What is measured, with which settings, and what exactly is played. The one place that says it: the service on the car plays it,
the phone gets its list from here, and tools/analyze.py knows from it where in a recording each sound must be.
Head unit Python 2.6, and Python 3."""
import re

RATE = 48000
SYNC = 7200                              # one timing chirp, 0.15 s
SHORT, LONG = 1 << 17, 1 << 18           # sweeps: 2.7 s, 5.5 s
PINK = RATE * 20
F0, F1 = 20.0, 20000.0                   # sweep
C0, C1 = 500.0, 8000.0                   # chirp
SWEEP_DB, PINK_DB, SYNC_DB = -12.0, -3.0, -12.0      # of full scale; the pink file has its own headroom: -20 dB RMS after this
TAIL = 1.0                               # the phone records on for so long

# ---------------------------------------------------------------- the settings the car's own Sound menu has, and only those.
# name -> (number in 0x0114 and place in the 0x0210 answer, highest value). Bass to fader: 0..20, 10 is the middle.
# Variable EQ, PowerBass and the volume ratio are read, never written: this car's menu does not have the first two, and what the car
# answers for Variable EQ (0x40) is not what one would write.
SETTINGS = {'bass': (0, 20), 'mid': (1, 20), 'treble': (2, 20), 'balance': (3, 20), 'fader': (4, 20), 'speed_volume': (6, 1),
            'surround': (7, 1), 'vip': (10, 1)}
ORDER = ('bass', 'mid', 'treble', 'balance', 'fader', 'speed_volume', 'surround', 'vip')
READ_ONLY = {'variable_eq': 5, 'beep': 8, 'volume_ratio': 9, 'power_bass': 11, 'welcome': 12}

FLAT = {'bass': 10, 'mid': 10, 'treble': 10, 'balance': 10, 'fader': 10, 'speed_volume': 0, 'surround': 0, 'vip': 0}


def _flat(**k):
    d = dict(FLAT)
    d.update(k)
    return d


OTHER = 'other'                          # an on/off setting: not what the owner has
PROFILES = {
    'asis': {},
    'surround_other': {'surround': OTHER},
    'tones_flat': {'bass': 10, 'mid': 10, 'treble': 10},
    'flat': FLAT,
    'flat_surround': _flat(surround=1),
    'bass_up': _flat(bass=15),
    'mid_up': _flat(mid=15),
    'treble_up': _flat(treble=15),
    'fader_0': _flat(fader=0),
    'fader_20': _flat(fader=20),
}


def values(profile, orig):
    """The settings of a profile as {name: value}, for a car whose own are orig."""
    out = {}
    for k, v in PROFILES[profile].items():
        out[k] = (0 if orig[k] else 1) if v == OTHER else v
    return out


# ---------------------------------------------------------------- where the phone is
POSITIONS = {
    'rest': "Its lower edge up and free: the microphone is there. Sit in the passenger seat and stay still.",
    'head': "Sit in the driver's seat. Move the phone slowly around your head while the noise plays.",
}

# id, name, profile, kind, position, in the short run, volume (steps from the one of the run)
_T = (
    ('silence', 'Silence', 'asis', 'silence', 'rest', 1, 0),
    ('asis', 'As the car is now', 'asis', 'full', 'rest', 1, 0),
    ('surround', 'Surround Sound switched over', 'surround_other', 'full', 'rest', 1, 0),
    ('tones', 'Bass, mid and treble at 0', 'tones_flat', 'pair', 'rest', 1, 0),
    ('flat', 'Everything flat', 'flat', 'full', 'rest', 1, 0),
    ('speakers', 'Six channels one by one', 'flat', 'disc', 'rest', 0, 0),
    ('levels', 'Quiet, middle, loud', 'flat', 'levels', 'rest', 0, 0),
    ('flat_surround', 'Flat, with Surround Sound', 'flat_surround', 'pair', 'rest', 0, 0),
    ('bass_up', 'Bass +5', 'bass_up', 'pair', 'rest', 0, 0),
    ('mid_up', 'Mid +5', 'mid_up', 'pair', 'rest', 0, 0),
    ('treble_up', 'Treble +5', 'treble_up', 'pair', 'rest', 0, 0),
    ('fader_0', 'Fader at one end', 'fader_0', 'pair', 'rest', 0, 0),
    ('fader_20', 'Fader at the other end', 'fader_20', 'pair', 'rest', 0, 0),
    ('again', 'As the car is now, again', 'asis', 'pair', 'rest', 1, 0),
    ('quieter', 'As it is, volume lower', 'asis', 'pair', 'rest', 0, -6),
    ('wave_asis', 'Around the head: as it is', 'asis', 'wave', 'head', 1, 0),
    ('wave_surround', 'Around the head: Surround switched over', 'surround_other', 'wave', 'head', 1, 0),
    ('wave_flat', 'Around the head: flat', 'flat', 'wave', 'head', 1, 0),
)


class Take(object):
    def __init__(self, t):
        self.id, self.name, self.profile, self.kind, self.pos, self.quick, self.vol = t
        self.secs = seconds(self.kind)


# ---------------------------------------------------------------- what is played
def _program(kind):
    """[(what, route, dB, gap after it in s)]. Routes: L, R, M (both, the same), S (both, one upside down), P (two independent noises),
    c0..c5 (FL FR C LFE SL SR of the AC-3 file)."""
    first = [('gap', '', 0.0, 1.0), ('sync', 'M', SYNC_DB, 0.25), ('sync', 'M', SYNC_DB, 0.6)]
    last = [('sync', 'M', SYNC_DB, 0.45), ('sync', 'M', SYNC_DB, 0.3)]
    if kind == 'silence':
        return first + [('gap', '', 0.0, 8.0)] + last
    if kind == 'pair':
        mid = [('short', 'L', SWEEP_DB, 0.9), ('short', 'R', SWEEP_DB, 0.9)]
    elif kind == 'full':
        mid = [('long', 'L', SWEEP_DB, 1.0), ('long', 'R', SWEEP_DB, 1.0), ('short', 'M', SWEEP_DB, 0.9), ('short', 'S', SWEEP_DB, 0.9)]
    elif kind == 'levels':
        mid = [('short', 'M', d, 0.9) for d in (-36.0, -24.0, -12.0)]
    elif kind == 'disc':
        first = [('gap', '', 0.0, 1.0), ('sync', 'c2', SYNC_DB, 0.25), ('sync', 'c2', SYNC_DB, 0.6)]
        last = [('sync', 'c2', SYNC_DB, 0.45), ('sync', 'c2', SYNC_DB, 0.3)]
        mid = [('lfe' if c == 3 else 'short', 'c%d' % c, SWEEP_DB - (6.0 if c == 3 else 0.0), 0.9) for c in range(6)]
    elif kind == 'wave':
        mid = [('pink', 'P', PINK_DB, 0.6)]
    elif kind == 'track':                # the file that any player can play (a phone by CarPlay, Bluetooth, USB)
        mid = _program('full')[3:-2] + [('pink', 'P', PINK_DB, 0.6)]
    else:
        raise ValueError(kind)
    return first + mid + last


LENGTH = {'gap': 0, 'sync': SYNC, 'short': SHORT, 'long': LONG, 'lfe': SHORT, 'pink': PINK}


def layout(kind):
    """([(what, route, dB, first sample, samples)], all samples) of one take."""
    out, at = [], 0
    for what, route, db, gap in _program(kind):
        n = LENGTH[what]
        if n:
            out.append((what, route, db, at, n))
        at += n + int(round(gap * RATE))
    return out, at


def seconds(kind):
    return layout(kind)[1] / float(RATE)


TAKES = [Take(t) for t in _T]
BY_ID = dict((t.id, t) for t in TAKES)


def pick(which):
    """'quick', 'all', or ids with commas or spaces between them -> [Take]; ValueError for an unknown one."""
    if which == 'quick':
        return [t for t in TAKES if t.quick]
    if which == 'all':
        return list(TAKES)
    out = []
    for i in re.split(r'[,\s]+', which.strip()):
        if i not in BY_ID:
            raise ValueError('no take %r' % i[:20])
        out.append(BY_ID[i])
    return out


# ---------------------------------------------------------------- the car's answers
VOL_AT = 47                              # our source 0x61 in the 0x0211 answer (measured: the knob moved it)


def setup(raw):
    """The 0x0210 answer (without 0x8210) -> {name: value}, or None when it cannot be one."""
    b = list(raw)
    if len(b) < 13:
        return None
    d = dict((k, b[i]) for k, (i, _m) in SETTINGS.items())
    if [k for k, (_i, m) in SETTINGS.items() if d[k] > m]:
        return None
    d.update((k, b[i]) for k, i in READ_ONLY.items())
    return d


def shown(k, v):
    """As the car's own screen says it."""
    if k in ('bass', 'mid', 'treble', 'balance', 'fader'):
        return '%+d' % (v - 10) if v != 10 else '0'
    return 'on' if v else 'off'
