#!/bin/bash
# run_ui.sh <script> <out> [module scenario ...]: the screen (headless) with the real service on a stand-in car (fake_car.py), the launcher's real
# Bluetooth helper on a stand-in module, and fake_phone.py behind it. Prints what failed.
set -u
D="$(cd "$(dirname "$0")/.." && pwd)"; B="$D/build/host/soundlab"; T="$2"; N="$1"; shift 2
rm -rf "$T"; mkdir -p "$T/data" "$T/mod" "$T/car" "$T/phone"
export G80_PLATFORM="${G80_PLATFORM:-$D/../g80-platform}" FAKE_CAR="$T/car" PYTHONDONTWRITEBYTECODE=1 PYTHONWARNINGS=ignore
S="$(mktemp -u /tmp/slui.XXXXXX)"     # a socket's path may not be long
echo '[13, 10, 13, 10, 8, 64, 1, 1, 1, 2, 0, 0, 0, 0, 0, 0]' >"$T/car/settings.json"; echo 15 >"$T/car/volume"
echo 'Dec 28 10:00:00 unit MMus[812]: [ 100.123] MW to Micom(6) : 01 10 00 02 01 00' >"$T/car/log.log"
printf '#!/bin/sh\nexec python3 "%s/tests/fake_phone.py" "%s" "%s"\n' "$D" "${TAKES:-asis,flat}" "$T/phone" >"$T/phone.sh"; chmod +x "$T/phone.sh"
F="python3 $D/tests/fake_car.py"
G80_SOUNDLAB_SET="$F set" G80_SOUNDLAB_SND="$F snd" G80_SOUNDLAB_PLAY="exec $F play" G80_SOUNDLAB_CARLOG="$T/car/log.log" G80_SOUNDLAB_SOCK="$S" G80_SOUNDLAB_FAST="${FAST:-0.3}" \
    G80_DATA_DIR="$T/data" G80_APP_DIR="$D/build/signals_app" python3 "$D/soundlabd.py" 2>"$T/service" & V=$!
python3 "$G80_PLATFORM/emulator/bt_sim.py" "$T/mod" "$T/phone.sh" "$@" & M=$!
for _ in $(seq 100); do [ -f "$T/mod/uart" ] && [ -S "$S" ] && break; sleep 0.05; done
read -r _ p < "$T/mod/uart"
G80_SOUNDLAB_SOCK="$S" G80_LOG_DIR="$T/log" G80_HEADLESS="$T/run" G80_SCRIPT="$D/tests/ui/$N.txt" G80_APP_DIR="$D/build/signals_app" G80_DATA_DIR="$T/data" \
    python3 "$D/tests/bridge.py" "$T/mod" "$B/soundlab" >"$T/out" 2>&1
rc=$?
sleep 1; case "$(ps -o state= -p "$p")" in T*) echo "ui $N: the phone app was left paused"; rc=1 ;; esac
kill $V $M; wait $V $M 2>/dev/null
[ "$(cat "$T/car/settings.json")" = '[13, 10, 13, 10, 8, 64, 1, 1, 1, 2, 0, 0, 0, 0, 0, 0]' ] || { echo "ui $N: the settings are not back"; rc=1; }
[ -z "${WANT:-}" ] || grep -q "$WANT" "$T/phone/got.jsonl" || { echo "ui $N: the phone did not get $WANT"; rc=1; }
echo "ui $N: exit $rc"; [ $rc = 0 ] || { tail -3 "$T/out"; tail -5 "$T/run/proto.txt"; tail -5 "$T/service"; }
exit $rc
