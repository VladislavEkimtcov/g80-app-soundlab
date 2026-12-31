# Sound Lab

Measures how a car sounds, with an Android phone as the microphone. For the head unit of g80-platform and Android 10 or newer (made for a Pixel 3 with Android 11).

- **In the car** the app plays test sounds through the whole path that music takes, once with the car's own settings and then with others (flat, Surround Sound off, one tone
  control at a time ...), and writes down every sound setting, volume, stream and mixer value the unit knows.
- **The phone app** leads: it connects by Bluetooth, says what to do, checks the loudness, records each sound and puts everything in one zip.
- **At home** `tools/analyze.py` turns the zip into curves and a report. The app corrects nothing.

**Your settings come back:** they are written to the card before the first change, put back and checked with the car at the end, after "Stop", when an app dies, and at the next
start when the power was lost in between. The app only uses settings that are in the car's own Sound menu. Nothing is played above volume 30.

While it is connected the phone's calls and music pause. Without Bluetooth, "Short" or "Long" on the car's screen plays the same by itself, and any recorder will do.

**Tested** on one car (2017 G80, 17-speaker Lexicon, December 2026) with a Pixel 3: 18 of 18 takes, the same take twice within 0.2 dB, the settings came back.

## Install

1. **The car:** the [G80 Apps installer](https://github.com/VladislavEkimtcov/g80-installer) puts Sound Lab on your SD card or USB stick. It needs the Apps launcher 1.17.0 or later.
2. **The phone:** download `soundlab.apk` from the [latest release](https://github.com/VladislavEkimtcov/g80-app-soundlab/releases/latest) on the phone, open it and allow the
   installation. It is not in the Play Store. Pair the phone with the car as for calls.
3. Parked, engine on, open **Apps → Sound Lab** in the car and Sound Lab on the phone; the phone says what to do.

A recording has your car's sounds and whatever is said in it. It stays on the phone (`Download/SoundLab`) until you send it to somebody.

## Build

`./test.sh` runs every test and builds; `./package.sh` makes `dist/soundlab-<version>.g80pkg`; `android/build.sh` makes `android/build/soundlab.apk` (no Gradle; JDK 17,
Android build-tools and `platforms;android-30`). It needs g80-platform (launcher 1.17.0) and g80-safety beside it, ffmpeg and numpy.

[docs/PROTOCOL.md](docs/PROTOCOL.md), [docs/ANALYSIS.md](docs/ANALYSIS.md). MIT licence.

Free. Not connected with Genesis, Hyundai, Harman or Google.
