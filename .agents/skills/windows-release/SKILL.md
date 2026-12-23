---
name: windows-release
description: Build and check the Windows executable and installer. Use when changing LoudStream.spec, installer.iss or dependencies, or when preparing a release.
---

# Windows release

1. Set the same version in `src/loudstream_core/__init__.py`, `pyproject.toml` and `Windows/installer.iss`, and in the README badges.
2. CI is green on Windows and Linux.
3. `cd Windows && pyinstaller LoudStream.spec`
4. Check that `dist/LoudStream` has no personal files: only `standards.json` and `Default.csv` under `customization`. The spec lists them one by one for this reason.
5. Put `ffmpeg.exe` and `ffplay.exe` in `Windows/ffmpeg_bin`, then `iscc Windows/installer.iss`.

## Check on a real Windows PC
- Clean install, and upgrade over the previous version: presets and settings appear in `%LOCALAPPDATA%\LoudStream`.
- Save an SMTP password, restart, send a test email. `settings.json` contains `dpapi:`, not the password.
- The installer notices a running LoudStream (`LoudStreamMutex`).
- Stop a stream for more than 30 s: one email. Restore it: one recovery.
- Log file: `%LOCALAPPDATA%\LoudStream\logs\loudstream.log`.
