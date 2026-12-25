---
name: windows-release
description: Build and check the Windows executable and installer. Use when changing LoudStream.spec, installer.iss or dependencies, or when preparing a release.
---

# Windows release

1. Set the same version in `src/loudstream_core/__init__.py`, `pyproject.toml` and `Windows/installer.iss`, and in the README badges. Put the release date in `CHANGELOG.md`.
2. CI is green. Its job `windows-installer` builds the installer, installs it and runs `tests/test_packaged.py`.
3. Publish the `LoudStream_installer` artifact of that run. To build by hand: `pip install --require-hashes -r requirements.lock`, then `cd Windows && pyinstaller LoudStream.spec`.
4. The package has no personal files: only `standards.json` and `Default.csv` under `customization`. The spec lists them one by one for this reason.
5. By hand: `python Windows/prepare_build.py` (fetches `ffplay.exe` by checksum, collects the licences), then `iscc Windows/installer.iss`.
6. Attach the FFmpeg source named in `licenses/THIRD-PARTY.txt` to the release: ffplay is GPL.

## Change a dependency
Change the version in `src/requirements.txt`, `requirements-dev.txt` or `Windows/requirements-build.txt`. Then run the command in the second line of `requirements.lock`; it keeps all other versions. To move the indirect ones to their newest versions, add `--upgrade`. The lock is for Python 3.12, on Windows and Linux.

## Check on a real Windows PC
- Clean install, and upgrade over the previous version: presets and settings appear in `%LOCALAPPDATA%\LoudStream`.
- Save an SMTP password, restart, send a test email. `settings.json` contains `dpapi:`, not the password.
- The installer notices a running LoudStream (`LoudStreamMutex`).
- Stop a stream for more than 30 s: one email. Restore it: one recovery.
- Turn on "Keep LoudStream running". End `LoudStreamHeadless.exe` in the Task Manager: the open window brings it back within seconds. End both: monitoring is back within two minutes, with one email. Close the last window: it stays closed. Restart Windows: it is back after login.
- Turn on "Go on without a window" and close the window with Yes: only `LoudStreamHeadless.exe` is left, and it still reports an outage. Open LoudStream twice: both windows show the streams, and a change in one appears in the other.
- With that option on, install again over it and then uninstall: no `LoudStream watchdog` task and no process is left.
- Log files: `%LOCALAPPDATA%\LoudStream\logs\loudstream.log`, `window.log` and `watchdog.log`.

## Endurance test
Run the release candidate for 7 days with the real streams. Leave a window open. Then copy `logs\usage.csv` (monitoring) and `logs\usage-window.csv` (window) and run for each
`python -m loudstream_core.usage path/to/usage.csv` in `src/`. It names restarts, gaps and growing memory, threads or handles.
