---
name: alert-engine
description: Rules for deciding when a stream is down, silent, unstable or recovered. Use when changing alerts.py, monitor.py, silence detection, timings, or when an alert was missed, false or repeated.
---

# Alert engine

`StreamAlertState.update(reading, now)` in `src/loudstream_core/alerts.py` is pure logic.

| From | Condition | To | Email |
|---|---|---|---|
| UP | drop | CHECKING | none |
| CHECKING | up for `confirm_sec` (30 s) | UP | none (`SETTLED`) |
| CHECKING | 3rd drop before settling | UNSTABLE | unstable |
| CHECKING, UNSTABLE | down for `confirm_sec` | DOWN | down |
| UNSTABLE, DOWN | up for `confirm_sec` | UP | recovered |
| DOWN | `reminder_sec` passed | DOWN | reminder |

## What each reading means
- **Bad**: disconnected at once; no audio for 10 s; momentary loudness below threshold for 5 s.
- **Good**: fresh audio above the threshold.
- **Neither**: short pause or late data. It keeps the current direction and never confirms a recovery.

## Traps already paid for
- Use **momentary** (400 ms) loudness, not short-term. The 3 s window lets a 0.2 s beep look like 3 s of audio, which used to reset outages.
- A drop starts when the problem began, not when it was recognised.
- Reconnect waits (`_RECONNECT_SEC`) must fit several attempts inside `confirm_sec`, or the waiting itself causes alerts.
- FFmpeg's own `reconnect` options stay off; they hide the drops that count as unstable.
- After the PC slept, no confirmation time may be earned (`_forgive_gap`).
- `Monitor` compares states instead of trusting single events, so a failed store or email enabled late still leads to a report.

## Changing it
1. Write the scenario with `Sim` in `tests/test_alerts.py`, e.g. `Sim().offline(5).audio(5)`. See it fail.
2. Change the rule. Keep 29 s / 31 s, beep, speech-pause and flapping tests passing.
3. Update the table here and in both READMEs.

Known and accepted: 20 s drops with more than 30 s of audio between them are only logged; 40 s down / 40 s up sends mail every cycle.
