# Sound Lab

Measures how a car sounds, with an Android phone as the microphone. For the head unit of g80-platform and Android 10 or newer (made for a Pixel 3 with Android 11).

- **In the car** the app plays test sounds through the whole path that music takes, once with the car's own settings and then with others (flat, Surround Sound off, one tone
  control at a time ...), and writes down every sound setting, volume, stream and mixer value the unit knows.
- **The phone app** leads: it connects by Bluetooth, says what to do, checks the loudness, records each sound and puts everything in one zip.
- **At home** `tools/analyze.py` turns the zip into curves and a report. The app corrects nothing.

**Your settings come back:** they are written to the card before the first change, put back and checked with the car at the end, after "Stop", when an app dies, and at the next
start when the power was lost in between. The app only uses settings that are in the car's own Sound menu. Nothing is played above volume 30.

While it is connected the phone's calls and music pause. Without Bluetooth, "Short" or "Long" on the car's screen plays the same by itself, and any recorder will do.

## Build

`./test.sh` runs every test and builds; `./package.sh` makes `dist/soundlab-<version>.g80pkg`; `android/build.sh` makes `android/build/soundlab.apk` (no Gradle; JDK 17,
Android build-tools and `platforms;android-30`). It needs g80-platform (launcher 1.17.0) and g80-safety beside it, ffmpeg and numpy.

[docs/PROTOCOL.md](docs/PROTOCOL.md), [docs/ANALYSIS.md](docs/ANALYSIS.md). MIT licence.
