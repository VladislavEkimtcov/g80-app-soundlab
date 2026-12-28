# The line between the phone and the car

The phone offers a Bluetooth serial port (UUID 0x1101); the car connects to it (g80-platform spec 30 section 13, `"bluetooth": "phone"`). JSON objects, one per
line, each with `"t"`. **The phone leads:** it asks for one take after the other. **The car knows:** the list of takes, the settings and the sounds are in `sl_plan.py`
and nowhere else.

| Phone to car | |
|---|---|
| `hello` name, app, session, now, raw | answers `who`, or first. `session`: the name of the folder and zip |
| `level` on: 1 / 0 | the loudness check: noise until `on: 0`, at most 90 s |
| `take` id, n, of | one take; n and of are only shown |
| `recording`, `norec` | answer to `rec`, within 8 s |
| `look` | the settings of this moment; nothing is played or changed (another player is measured) |
| `stop`, `finish` | end: everything is put back. `stop` in the middle of a take too |
| `place` text, `ping` | show a line in the car; `pong` |

| Car to phone | |
|---|---|
| `who` | who are you? (after the connection) |
| `hello` app, takes, positions, vol_max, track | the plan: id, name, kind, pos, secs, quick |
| `state` state, text, sub, n, of, left, total, vol, own, bad | what the car's screen shows. state: idle open level set turn place play ready close |
| `rec` id, kind, profile, exact, raw, values, volume, secs | the car is set; start recording |
| `end` the same, begun, volume_after, disturbed | the take is over. disturbed: the car's own voice came into it |
| `level` volume, `look` raw, values, volumes, source, stream | answers |
| `file` name, n, of, size, data | a part of `session.jsonl` or `car.txt`: base64 of zlib |
| `over` why, text | the session ends: finish stop phone driver sound loud card bus player disc idle error |
| `closed` restored, saved, settings | all is put back (`restored`), and as the car says it now |

The car ends a session by itself after 90 s without an order, when the link goes, when the app leaves the screen, when the driver picks another source, and when the car leaves P.
