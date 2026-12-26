# Before a release

Checks that no automated test covers. How to build is in the skill [windows-release](../.agents/skills/windows-release/SKILL.md).

## Check on a real Windows PC
- Clean install, and upgrade over the previous version: presets and settings appear in `%LOCALAPPDATA%\LoudStream`.
- After an upgrade from 1.1 the Start menu has one entry to uninstall, in the language of the installer.
- Save an SMTP password, restart, send a test email. `settings.json` contains `dpapi:`, not the password.
- The installer notices a running LoudStream (`LoudStreamMutex`).
- Stop a stream for more than 30 s: one email. Restore it: one recovery.
- Turn on "Keep LoudStream running". End `LoudStreamHeadless.exe` in the Task Manager: the open window brings it back within seconds. End both: monitoring is back within two minutes, with one email. Close the last window: it stays closed. Restart Windows: it is back after login.
- With "Keep LoudStream running" on, log in again so that the watchdog opens the window. Suspend `LoudStreamHeadless.exe` (the one named in `heartbeat.json`) in the Resource Monitor: after one to two minutes monitoring is back, and the window was not closed.
- Turn on "Go on without a window" and close the window with Yes: only `LoudStreamHeadless.exe` is left, and it still reports an outage. Open LoudStream twice: both windows show the streams, and a change in one appears in the other.
- With that option on, install again over it and then uninstall: no `LoudStream watchdog` task and no process is left.
- Log files: `%LOCALAPPDATA%\LoudStream\logs\loudstream.log`, `window.log` and `watchdog.log`.

## Endurance test
Run the release candidate for 7 days with the real streams. Leave a window open. Then copy `logs\usage.csv` (monitoring) and `logs\usage-window.csv` (window), and run this in `src/` for each of them:

```bash
python -m loudstream_core.usage path/to/usage.csv
```

It names restarts, gaps and growing memory, threads or handles.
