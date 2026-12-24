# Changelog

What changes for the people who use LoudStream. The newest version is first.

## 1.2.0 (not released yet)

**Update from 1.1:** version 1.1 can lose alerts. After the update, open LoudStream and send a test email. If it fails, enter the SMTP password again.

### Can change what you see after the update
- The certificates of HTTPS streams are verified. A station with an expired or self-signed one is now reported as down.
- Alerts follow new rules: a problem is reported after 30 seconds without interruption (adjustable). The old "minutes of silence" setting is not converted.
- Streams that refuse the connection are retried at most every 5 minutes, so a corrected one can take that long to return.

### New
- **Keep LoudStream running** (Windows): starts it after login and after a crash, and reports from when to when nothing was monitored.
- Emails for unstable streams and for one silent stereo channel.
- Emails wait on disk until the mail server accepts them, for up to 24 hours. The window says in red if they fail.
- One email instead of one for each station if the monitoring PC has lost its connection.
- Every preset row that cannot be used is reported.
- Memory and threads are recorded every 10 minutes in `logs\usage.csv`, to check long operation.
- The window and the emails give the reason why a stream is down.

### Fixed
- No repeated email after loading a preset again during an outage, or from several open LoudStream windows.
- A malformed answer from a server, a locked or full disk, or a damaged preset no longer stops the monitoring or the start.
- A receiver or email sender that dies or hangs is replaced.

### Security
- Logins and tokens in stream addresses are left out of emails, logs and the window. Logs of older versions can still contain them.
- LoudStream asks before it saves the SMTP password unencrypted, if the system cannot protect it.

### Installer
- `ffmpeg.exe` was not needed and is removed. `ffplay.exe` is a fixed version, and all licenses are included.
- User data is now in `%LOCALAPPDATA%\LoudStream`. Presets and settings of 1.1 are copied there once.

## 1.1.0 (2026-10-31)

- Short-term loudness in LUFS, silence detection and email alerts.
- License changed from MIT to GPLv3.

## 1.0.0 (2026-08-14)

- First public release.
