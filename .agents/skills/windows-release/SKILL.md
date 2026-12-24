---
name: windows-release
description: Build and check the Windows executable and installer. Use when changing LoudStream.spec, installer.iss or dependencies, or when preparing a release.
---

# Windows release

1. Set the same version in `src/loudstream_core/__init__.py`, `pyproject.toml` and `Windows/installer.iss`, and in the README badges. Put the release date in `CHANGELOG.md`.
2. CI is green. Its job `windows-installer` builds the installer, installs it and runs `tests/test_packaged.py`.
3. Publish the `LoudStream_installer` artifact of that run. To build by hand: `pip install -r requirements-dev.txt -r Windows/requirements-build.txt`, then `cd Windows && pyinstaller LoudStream.spec`.
4. The package has no personal files: only `standards.json` and `Default.csv` under `customization`. The spec lists them one by one for this reason.
5. By hand: `python Windows/prepare_build.py` (fetches `ffplay.exe` by checksum, collects the licences), then `iscc Windows/installer.iss`.
6. Attach the FFmpeg source named in `licenses/THIRD-PARTY.txt` to the release: ffplay is GPL.

## Check on a real Windows PC
- Clean install, and upgrade over the previous version: presets and settings appear in `%LOCALAPPDATA%\LoudStream`.
- Save an SMTP password, restart, send a test email. `settings.json` contains `dpapi:`, not the password.
- The installer notices a running LoudStream (`LoudStreamMutex`).
- Stop a stream for more than 30 s: one email. Restore it: one recovery.
- Turn on "Keep LoudStream running". End `LoudStream.exe` in the Task Manager: it is back within two minutes, with one email. Close the window: it stays closed. Restart Windows: it is back after login.
- With that option on, install again over it and then uninstall: no `LoudStream watchdog` task and no process is left.
- Log files: `%LOCALAPPDATA%\LoudStream\logs\loudstream.log` and `watchdog.log`.

## Endurance test
Run the release candidate for 7 days with the real streams. Then copy `logs\usage.csv` and run
`python -m loudstream_core.usage path/to/usage.csv` in `src/`. It names restarts, gaps and growing memory, threads or handles.
