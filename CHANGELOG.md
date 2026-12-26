# Changelog

What changes for the people who use LoudStream. The newest version is first.

## 1.2.0 (not released yet)

**Update from 1.1:** version 1.1 can lose alerts. After the update, open LoudStream and send a test email. If it fails, enter the SMTP password again.

### Can change what you see after the update
- The certificates of HTTPS streams are verified. A station with an expired or self-signed one is now reported as down.
- Alerts follow new rules: a problem is reported after 30 seconds without interruption (adjustable). The old "minutes of silence" setting is not converted.
- Silence is now below -45 LUFS instead of -40, so quiet music causes fewer alerts. If you have saved your options before, your own value stays: change it in **Options → Silence threshold (LUFS)**.
- Streams that refuse the connection are retried at most every 5 minutes, so a corrected one can take that long to return.

### New
- Up to 124 streams instead of 16. **Meters** shows 16 on a page, and the page buttons warn about the others.
- **Overview**: all streams on one screen, each with its name, level and a small fader. A stream with a problem turns yellow or red. A click shows the details: waveform and spectrum side by side, and the title of the song that the station sends.
- Monitoring is now a program of its own, `LoudStreamHeadless`. You can open several windows on the same streams, and a window that is closed or crashes does not interrupt it.
- **Go on without a window**: monitoring goes on after the last window is closed, or on a PC without a screen.
- Streams are received in separate processes. A crash while decoding one no longer ends LoudStream.
- **Keep LoudStream running** (Windows): starts it after login and after a crash, and reports from when to when nothing was monitored.
- Emails for unstable streams and for one silent stereo channel.
- Emails wait on disk until the mail server accepts them, for up to 24 hours. The window says in red if they fail.
- One email instead of one for each station if the monitoring PC has lost its connection.
- Every preset row that cannot be used is reported.
- Memory and threads are recorded every 10 minutes in `logs\usage.csv`, to check long operation.
- The window and the emails give the reason why a stream is down.

### Fixed
- No repeated email after loading a preset again during an outage, or from several open LoudStream windows.
- A song title or station name with an accent in an old encoding no longer makes a working stream look down.
- A malformed answer from a server, a locked or full disk, or a damaged preset no longer stops the monitoring or the start.
- A damaged, missing or unreadable settings file no longer turns the emails off: the last good settings are used, and you are told.
- A receiver or email sender that dies or hangs is replaced.
- Streams with a high sample rate, such as 88.2 kHz, no longer keep several processor cores busy for nothing.
- An email that the mail server refuses for every recipient is tried again for up to 24 hours.
- The log names a stream without a name by its address.

### Security
- Logins and tokens in stream addresses are left out of emails, logs and the window. Logs of older versions can still contain them.
- LoudStream asks before it saves the SMTP password unencrypted, if the system cannot protect it.

### Installer
- `ffmpeg.exe` was not needed and is removed. `ffplay.exe` is a fixed version, and all licenses are included.
- User data is now in `%LOCALAPPDATA%\LoudStream`. Presets and settings of 1.1 are copied there once.
- The Start menu entry to uninstall is in the language of the installer.

## 1.1.0 (2026-10-31)

- Short-term loudness in LUFS, silence detection and email alerts.
- License changed from MIT to GPLv3.

## 1.0.0 (2026-08-14)

- First public release.
