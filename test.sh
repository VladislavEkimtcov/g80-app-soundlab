#!/usr/bin/env bash
# test.sh: every host test, those that do not depend on each other at the same time. Exit 0 = all pass. About half a minute;
# one that is not done after G80_TEST_LIMIT seconds (240) fails and says where it stood.
#   service*    soundlabd.py on a stand-in car: takes, stop, crash, power off, a car that does not listen (Python 3, and 2.7 when it is there)
#   analyze     the signals and tools/analyze.py against a made-up car with known faults
#   ui_*        the screen with the real service and the launcher's real Bluetooth helper. Screenshots: build/host/soundlab/ui_*/run
#   android     the phone app builds. (tests/android_e2e.py drives it in an Android emulator, tests/emulator_e2e.sh the car app in the car's)
set -uo pipefail
D="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export G80_PLATFORM="${G80_PLATFORM:-$D/../g80-platform}"
B="$D/build/host/soundlab"
exec 3<&-   # never hand an inherited fd 3 (the launcher protocol) to the app under test
cd "$D" || exit 1
[ -f build/signals_app/data/disc.ac3 ] || python3 tools/make_signals.py build/signals_app/data || exit 1
"$D/build.sh" host >/dev/null || exit 1
L="$B/logs"; rm -rf "$L"; mkdir -p "$L"
names=(); pids=()
job() { local n="$1"; shift; { SECONDS=0; python3 tests/limit.py "${G80_TEST_LIMIT:-240}" "$@"; r=$?; echo "$SECONDS s" >"$L/$n.time"; exit $r; } >"$L/$n" 2>&1 & names+=("$n"); pids+=($!); }
job service python3 tests/test_service.py
P2="$(ls -d "$HOME"/.pyenv/versions/2.7.*/bin/python 2>/dev/null | tail -1)"
[ -z "$P2" ] || job service_py2 env G80_TEST_PYTHON="$P2" python3 tests/test_service.py
job analyze python3 tests/test_analyze.py
job ui_phone env WANT='"closed"' tests/run_ui.sh phone "$B/ui_phone" phoneapp
job ui_nophone tests/run_ui.sh nophone "$B/ui_nophone"
job target "$D/build.sh" target
[ ! -d /opt/homebrew/share/android-commandlinetools/platforms/android-30 ] || job android android/build.sh
rc=0
for i in "${!pids[@]}"; do
    if wait "${pids[$i]}"; then echo "ok    ${names[$i]} ($(cat "$L/${names[$i]}.time"))"; else echo "FAIL  ${names[$i]}"; cat "$L/${names[$i]}"; rc=1; fi
done
[ $rc = 0 ] && echo "test.sh: all passed"
exit $rc
