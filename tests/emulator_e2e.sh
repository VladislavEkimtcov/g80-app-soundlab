#!/bin/bash
# Emulator E2E, instance 1: Sound Lab from its tile in the real launcher, on the unit's real MICOM manager, sound driver and Python 2.6, with a phone
# (fake_phone.py) behind the serial port of the paired phone. g80-platform's tests/emulator_bt.sh boots the unit and tests the Bluetooth part itself
# (its first lines say what it needs once before); this goes on where it stops. Pictures: build/e2e/. Stops the emulator at the end.
# Not real here: no S/PDIF and no amplifier (the sound goes to the emulated card), the MICOM only remembers the settings (SHIMS.md M12).
set -u
D=$(cd "$(dirname "$0")/.." && pwd); P="${G80_PLATFORM:-$D/../g80-platform}"; export G80_PLATFORM="$P" G80_INSTANCE=1
emu="$P/emulator/g80emu"; W=http://127.0.0.1:8080; EV="$D/build/e2e"; mkdir -p "$EV"
BAD=0; ok() { echo "  PASS $*"; }; bad() { echo "  FAIL $*"; BAD=$((BAD + 1)); }
gx() { "$emu" exec "$1" "${2:-30}" 2>/dev/null | tr -d '\r'; }
until_guest() { local end=$((SECONDS + $1)); while [ $SECONDS -lt $end ]; do gx "$2 && echo GOT" 12 | grep -q '^GOT' && return 0; sleep 0.5; done; return 1; }
key() { curl -s -XPOST "$W/api/key" -d "{\"id\":\"$1\",\"action\":\"tap\"}" >/dev/null; sleep "${2:-1}"; }
jog() { curl -s -XPOST "$W/api/jog" -d "{\"dial\":\"ccp\",\"steps\":$1}" >/dev/null; sleep "${2:-1.5}"; }
tap() { curl -s -XPOST "$W/api/touch" -d "{\"x\":$1,\"y\":$2,\"action\":\"down\"}" >/dev/null; sleep 0.12; curl -s -XPOST "$W/api/touch" -d "{\"x\":$1,\"y\":$2,\"action\":\"up\"}" >/dev/null; }
shot() { sleep 0.5; "$emu" shot "$EV/$1.png" >/dev/null 2>&1; }
lines() { gx "wc -l < $1" | tr -dc 0-9; }
LL=/usr_data/g80/log/launcher.log; CL=/log_data/log/log.log; G=/tmp/slphone; ERR=/tmp/g80svc-soundlab.err
setup() { gx "grep -a 'MICOM to MW([0-9]*) : 82 10' $CL | tail -1" | sed 's/.*: 82 10 00 10 //' | cut -c1-47 | tr -d '\n'; }
"$D/build.sh" target >/dev/null || exit 1
rm -rf "$EV/soundlab"; cp -R "$D/build/soundlab" "$EV/soundlab"
sed 's|^exec|export G80_SOUNDLAB_PLAY="exec aplay -v -D plughw:0,0 -t raw -f S16_LE -r 48000 -c 2 --buffer-time=300000"\nexec|' "$D/soundlab_service.sh" >"$EV/soundlab/bin/soundlab-service"
[ -n "${E2E_STAY:-}" ] || trap 'kill "$(cat "$P/build/e2e/bt/web.pid")" 2>/dev/null; "$emu" stop >/dev/null 2>&1' EXIT     # E2E_STAY=1: leaves the unit up
# E2E_UP=1: the unit is up from an earlier run with E2E_STAY=1; only this part, with this phone (the app and its service are the ones on the card)
if [ -n "${E2E_UP:-}" ]; then
    "$emu" push "$D/tests/fake_phone.py" /tmp/btphone >/dev/null; gx "chmod 755 /tmp/btphone; pkill -9 -f 'python /tmp/btphone'; kill -9 \$(pidof soundlab); rm -rf $G"; sleep 8
else BT_PHONE="$D/tests/fake_phone.py" BT_APP="$EV/soundlab" "$P/tests/emulator_bt.sh" --keep || exit 1; fi
u0=$(gx "cut -d' ' -f1 /proc/uptime")
OWN="0c 09 0e 0b 07 40 01 01 01 02"      # somebody's settings, none of them flat: only so "flat" and "back" mean something
python3 - "$OWN" <<'PY' || exit 1
import socket, sys
s = socket.create_connection(("127.0.0.1", 4561), 3); s.sendall(("sound %s\n" % sys.argv[1]).encode()); s.close()
PY

echo "== from its tile"
gx "pgrep -f lib/soundlabd.py >/dev/null && echo GOT" | grep -q GOT && ok "the service runs" || bad "no service: $(gx "tail -5 $ERR; tail -5 $LL")"
others() { gx "ps -eo args | grep -v service | grep -c '[/]g80apps/[a-z0-9]*/bin/'" | tr -dc 0-9; }     # an app is open: a tap came twice and hit the grid
open() { local i; for i in 1 2 3; do open_once && break; done; sleep 2; key ccp_push 0.5; }      # push: I'm a passenger (the emulator is not in P)
open_once() {
    local i s n
    for i in 1 2 3; do key ccp_home 4; s=$(lines $LL); tap 365 240; until_guest 45 "tail -n +$((s + 1)) $LL | grep -q ' scan: '" && break; done
    for _ in 1 2 3 4; do [ "$(others)" = 0 ] && break; echo "       another app is open: back"; key ccp_back 2; done
    sleep 1; n=$(gx "grep scan: $LL | tail -1" | sed 's/.*apps (\(.*\) ).*/\1/' | tr ' ' '\n' | grep -v '^$' | grep -n -x soundlab | cut -d: -f1)
    jog -12 3; [ "${n:-1}" -gt 1 ] && jog $((n - 1)); key ccp_push 1; until_guest 15 "pidof soundlab >/dev/null"
}
open; shot 1_open
gx "pidof soundlab" | grep -q '[0-9]' && ok "it runs" || bad "it does not run: $(gx "tail -5 $LL")"
until_guest 60 "grep -q '\"t\": \"hello\"' $G/got.jsonl" && ok "the phone is connected by itself" || { bad "no phone: $(gx "grep ' bt: ' $LL | tail; tail -5 $ERR")"; echo "RESULT $BAD failed, stopped here"; exit 1; }
until_guest 60 "grep -q '\"t\": \"rec\"' $G/got.jsonl" && ok "the first take" || { bad "no take: $(gx "tail -c 600 $G/got.jsonl; tail -8 $ERR")"; echo "RESULT $BAD failed, stopped here"; exit 1; }
sleep 3; shot 2_take; mid=$(setup); echo "       settings in the take: $mid"
case "$mid" in "0a 0a 0a 0b 07 "*) ok "bass, mid, treble are flat, the rest is the owner's" ;; *) bad "not flat: $mid" ;; esac
until_guest 90 "grep -q '\"t\": \"closed\"' $G/got.jsonl" && ok "all takes, and closed" || bad "not closed: $(gx "tail -c 600 $G/got.jsonl; tail -8 $ERR")"
shot 3_closed
gx "grep '\"t\": \"closed\"' $G/got.jsonl" | tee "$EV/closed.json" | grep -q '"restored": true.*"saved": true' && ok "restored, saved" || bad "$(cat "$EV/closed.json")"
now=$(setup); case "$now" in "$OWN"*) ok "the settings are back: $now" ;; *) bad "settings now: $now" ;; esac
gx "cat $G/session.jsonl" >"$EV/session.jsonl"; gx "cat $G/car.txt" 60 >"$EV/car.txt"
python3 - "$EV/session.jsonl" "$OWN" <<'PY' && ok "the record: two takes, 48 kHz stereo, the same settings before and after" || bad "the record: $(tail -c 800 "$EV/session.jsonl")"
import json, re, sys
e = [json.loads(x) for x in open(sys.argv[1]) if x.startswith("{")]
s = [x["raw"] for x in e if x["e"] == "settings"]
assert [x["id"] for x in e if x["e"] == "take"] == ["tones", "speakers"] and all(x["exact"] for x in e if x["e"] == "take")
assert len(s) == 2 and s[0] == s[1], s
assert s[0][:10] == [int(x, 16) for x in sys.argv[2].split()], s
t = [x for x in e if x["e"] == "stream"]
assert len(t) == 2 and all(re.search(r"rate +: 48000", x["player"]) and re.search(r"channels +: 2", x["player"]) and "/dev/snd/pcm" in x["text"] for x in t), t
PY
echo "       car.txt: $(wc -c <"$EV/car.txt") bytes: $(grep '^=====' "$EV/car.txt" | cut -c7- | tr '\n' ',')"
[ "$(grep -c '^=====' "$EV/car.txt")" -gt 14 ] && grep -q 'Mixer\|numid=' "$EV/car.txt" && ok "the unit's sound setup is in it" || bad "car.txt is thin"
gx "cmp $G/session.jsonl /navi/Documents/soundlab/sessions/e2e/session.jsonl && echo GOT" | grep -q GOT && ok "the same on the card" || bad "not on the card: $(gx "ls -lR /navi/Documents/soundlab | head")"
gx "grep -q ' /navi .*[ ,]ro[, ]' /proc/mounts && echo ro || grep ' /navi ' /proc/mounts"

echo "== the app is killed in the middle"
gx "rm -f $G/got.jsonl; kill -9 \$(pidof soundlab)"; sleep 10; open
until_guest 60 "grep -q '\"t\": \"rec\"' $G/got.jsonl" || bad "no second run: $(gx "tail -5 $ERR")"
sleep 3; now=$(setup); case "$now" in "0a 0a 0a "*) ok "flat again: $now" ;; *) bad "not flat before the kill: $now" ;; esac; gx "kill -9 \$(pidof soundlab)"
until_guest 12 "tail -3 $ERR | grep -q 'ended: '"; sleep 3; now=$(setup)
case "$now" in "$OWN"*) ok "the settings are back" ;; *) bad "settings now: $now" ;; esac
gx "grep -c 'card: \|journal is still open' $ERR" | grep -q '^0' && ok "the card took everything, also after the kill" || bad "card: $(gx "grep 'card: \|journal' $ERR")"
gx "grep -c '\"e\": \"close\"' /navi/Documents/soundlab/sessions/e2e/session.jsonl" | grep -q '^2' && ok "both runs are closed in the record" || bad "the record of the killed run is missing"
gx "ps -eo args | grep -c '[s]l_set.py'" | grep -q '^0' && ok "no helper is left" || bad "a helper is left"
gx "ps -eo pid,user,rss,args | grep '[l]ib/soundlabd' | cut -c1-90; tail -6 $ERR"
u1=$(gx "cut -d' ' -f1 /proc/uptime")
python3 -c "import sys; sys.exit(not float(sys.argv[2]) > float(sys.argv[1]))" "$u0" "$u1" && ok "no restart ($u0 -> $u1 s)" || bad "the unit restarted ($u0 -> $u1)"
echo "RESULT $BAD failed, $SECONDS s"; [ $BAD = 0 ]
