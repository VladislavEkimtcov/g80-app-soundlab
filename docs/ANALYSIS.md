# Reading a measurement

For whoever analyses it, person or agent. The phone's zip (`Download/SoundLab/soundlab-<date>.zip`) has everything:

| File | |
|---|---|
| `NN_<take>.wav` | 48 kHz float, mono, nothing done to it. `NN_other_<how>.wav`: another player with the test track |
| `takes.jsonl` | one line for each recording: file, peak, floor, the phone's microphone with its own frequency response when the phone knows it, and `car`: the settings the car **answered** in this take (`raw`: all bytes, g80-platform `docs/63_sound_settings.md`), volume, `exact` = it took all of them |
| `N_session.jsonl` | the car's record: settings and all 52 volumes before and after, amplifier version, source, every take; `stream`: `player` = the rate and format the device really took for our sound (aplay -v), `text` = which program has which device open (the unit's kernel tells no rate for the sound of others) |
| `N_car.txt` | the unit's audio setup: sound cards, codecs, mixer, ALSA and PulseAudio configuration and streams, the settings database, the sound messages of the car's log |
| `talk.jsonl` | what phone and car said to each other |

```bash
python3 tools/analyze.py soundlab-<date>.zip -o out        # out/report.md, curves.csv, data.json, pictures with matplotlib
python3 tools/analyze.py recording.m4a --session session.jsonl -o out      # without Bluetooth: one long recording; session.jsonl is on the
                                                                          # car's card, Documents/soundlab/sessions/<name>/
```

## In this order

1. **"Can it be trusted?"** first. Differences smaller than the one between `asis` and `again` mean nothing.
2. **What each setting really does** (`bass_up`, `mid_up`, `treble_up`, `tones` against `flat`): the amplifier's tone controls, their center and width. A bass control that
   reaches to 300 Hz makes mud by itself.
3. **`asis` against `flat` and `surround`**: how much of the complaint is made by the settings. Surround also changes the time, not only the level: compare the rows of "Time",
   and "opposite in both" with "the same in both".
4. **`flat`, and `wave_flat`**: what is left is the car: speakers, crossovers, cabin. `wave_*` is the mean around the head and the better judge of balance; `rest` is
   one point, good for differences only.
5. **Both channels together against their powers added**: holes at 150 to 600 Hz are the left and right side canceling at one seat. No tone control repairs those.
6. **`levels`, `quieter`**: does the amplifier change its curve with loudness (its own loudness or limiter)?
7. **`speakers`**: a channel that is weak, dull, or late against its twin: a speaker or a crossover.
8. **`track <player>` against `asis`**: what that phone's way into the car does. A constant difference is only volume. A lost top or bottom, or a limiter, is not.

## What it cannot say

- Absolute level, and the ends of the curve: a phone microphone is not calibrated; below about 60 Hz and above 8 kHz only differences between takes count. Android's own
  microphone curve, when the phone gives one, is taken out (`--no-mic-curve` leaves it in).
- How it sounds in motion: Speed Dependent Volume and road noise.
- Which end of the fader is the front: it is only called -10 and +10. The takes `fader_0` and `fader_20` differ in arrival time and in treble; that tells.

## The signals

Exponential sweeps (20 Hz to 20 kHz, 2.7 and 5.5 s) at -12 dB, pink noise at -20 dB RMS (left and right independent), four chirps in each take: their distances find the take in
the recording and compare the two clocks. The six channels go out as 5.1 AC-3. `sl_plan.py` has the exact places, `tools/make_signals.py` the sounds, `tests/test_analyze.py` a
made-up car whose known faults the analysis has to find.
