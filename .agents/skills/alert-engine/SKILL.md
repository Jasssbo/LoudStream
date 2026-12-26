---
name: alert-engine
description: Rules for deciding when a stream is down, silent, unstable or recovered. Use when changing alerts.py, monitor.py, silence detection, timings, or when an alert was missed, false or repeated.
---

# Alert engine

`StreamAlertState.update(reading, now)` in `src/loudstream_core/alerts.py` is pure logic. The numbers are in `AlertPolicy`; the table in the README is what users are promised.

- CHECKING is never reported. If it ends well, the event is `SETTLED`, which sends no email.
- UNSTABLE can still become DOWN, and that is a second email. DOWN never becomes UNSTABLE.

`ChannelAlert` is separate: one side silent while the other has sound is an incident with its own store key (`.../channel`), because the stream is not down. Only time with sound counts, for the problem and for the repair.

## What each reading means
- **Bad**: disconnected at once; no audio for `stall_sec`; silence for `silence_min_sec` of playing time.
- **Good**: `loud_total` grew, i.e. sound arrived since the last check.
- **Neither**: short pause or late data. It keeps the current direction and never confirms a recovery.

## Traps already paid for
- Use **momentary** (400 ms) loudness, not short-term. The 3 s window lets a 0.2 s beep look like 3 s of audio, which used to reset outages.
- Measure silence in **playing time**, in the worker. HLS delivers 6 s at once and then nothing; sampling the latest level made a stream with a quiet segment end look silent for ever.
- While disconnected, only a **failed attempt** proves the stream is still down (`_confirmed`). `RetryPolicy.wait_after` schedules one just after `confirm_sec`. Waiting time alone made up to half of all 20 s outages look like 30 s.
- Data without decodable audio must end the connection (`_UNDECODABLE_SEC`, `_READ_TIMEOUT_SEC`); socket timeouts do not notice it.
- If all streams and the mail server are unreachable, this PC is offline (`connectivity.py`): hold alerts back, never blame the stations.
- A mail server in the local network proves nothing. Then alerts are held back only if several outside servers vanish together, none gives any answer (a 404 is one, `answered_at`), and global recipients exist who are told instead.
- A drop starts when the problem began, not when it was recognised.
- Reconnect waits (`_RECONNECT_SEC` in `retry_policy.py`) must fit several attempts inside `confirm_sec`, or the waiting itself causes alerts.
- FFmpeg's own `reconnect` options stay off; they hide the drops that count as unstable.
- Stations send song titles in Latin-1. Text beside the audio must never end a connection (`metadata_errors`).
- After the PC slept, no confirmation time may be earned (`_forgive_gap`).
- `Monitor` compares states instead of trusting single events, so a failed store or email enabled late still leads to a report.

## Changing it
1. Write the scenario with `Sim` in `tests/test_alerts.py`, e.g. `Sim().offline(5).audio(5)`.
2. Change the rule. Keep 29 s / 31 s, beep, speech-pause and flapping tests passing.
3. Update the table in both READMEs.

Failures seen in the field belong in `tests/test_field_failures.py`, with real audio and real servers.

Known and accepted: 20 s drops with more than 30 s of audio between them are only logged; 40 s down / 40 s up sends mail every cycle.
